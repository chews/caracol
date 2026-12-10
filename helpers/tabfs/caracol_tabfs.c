// caracol_tabfs: the TabFS mount helper of the Caracol browser.
//
// Derived from TabFS/fs/tabfs.c of osnr/TabFS (commit cdf0f2e).
// Copyright (c) Omar Rizwan and the TabFS contributors; changes for Caracol
// copyright 2026 The Caracol Authors.
//
// This program is free software: you can redistribute it and/or modify it
// under the terms of the GNU General Public License as published by the Free
// Software Foundation, either version 3 of the License, or (at your option)
// any later version. It is distributed WITHOUT ANY WARRANTY; see COPYING.
//
// Wire protocol: docs/contracts/tabfs_protocol.md. Changes from upstream:
// mount point from argv; no system() calls (no killing other processes, no
// forced unmount of other mounts); logs to stderr; request ids from a counter;
// 1 MiB cap on both directions; reads and writes split into 512 KiB requests;
// readdir names unescaped; getattr scanned into ints; exits and unmounts when
// stdin closes or on SIGTERM/SIGINT/SIGHUP. Two FUSE libraries, chosen at build time
// (see Makefile): FUSE-T (CARACOL_BACKEND_FUSET) or macFUSE with its FSKit backend
// (CARACOL_BACKEND_MACFUSE).

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/param.h>
#include <sys/stat.h>
#include <sys/ucred.h>
#include <time.h>
#include <unistd.h>

#include <fuse.h>

#include "vendor/frozen.h"
#include "vendor/frozen.c"

#define eprintln(fmt, ...) fprintf(stderr, "caracol_tabfs: " fmt "\n", ##__VA_ARGS__)

#define MAX_MESSAGE_SIZE ((size_t)(1024 * 1024))
#define MAX_IO_CHUNK ((size_t)(512 * 1024))

enum {
    EXIT_OK = 0,
    EXIT_USAGE = 2,
    EXIT_MOUNT_FAILED = 3,
    EXIT_BAD_PEER = 4,
};

static char *g_mountpoint;
static struct fuse_chan *g_chan;
static char g_real_mountpoint[PATH_MAX];  // resolved without touching the mount itself
static atomic_int g_mounting;                 // fuse_mount() is running
static atomic_int g_mounted;
static atomic_int g_unmount_started;
static atomic_int g_shutting_down;
static atomic_int g_exit_code;
static atomic_uint g_next_id = 1;
static time_t g_mount_time;
static struct fuse *g_fuse;

#include "change_time.h"

// Protects writing to stdout and the waiters list.
static pthread_mutex_t write_lock = PTHREAD_MUTEX_INITIALIZER;

struct resumedata {
    unsigned int id;
    int msgpipe[2];
    char *data;  // NULL when woken by shutdown.
    size_t size;
};

static struct resumedata **waiters;
static size_t numwaiters;

static void shutdown_fs(int exit_code);

// 1 on success, 0 on EOF or error.
static int read_full(int fd, void *buf, size_t sz) {
    size_t sofar = 0;
    while (sofar < sz) {
        ssize_t rv = read(fd, (char *)buf + sofar, sz - sofar);
        if (rv == -1) {
            if (errno == EINTR || errno == EAGAIN) continue;
            return 0;
        }
        if (rv == 0) return 0;
        sofar += (size_t)rv;
    }
    return 1;
}

static int write_full(int fd, const void *buf, size_t sz) {
    size_t sofar = 0;
    while (sofar < sz) {
        ssize_t rv = write(fd, (const char *)buf + sofar, sz - sofar);
        if (rv == -1) {
            if (errno == EINTR || errno == EAGAIN) continue;
            return 0;
        }
        if (rv == 0) return 0;
        sofar += (size_t)rv;
    }
    return 1;
}

// Caller holds write_lock.
static int write_frame_locked(const char *json, size_t len) {
    uint32_t size_4bytes = (uint32_t)len;
    return write_full(STDOUT_FILENO, &size_4bytes, sizeof(size_4bytes)) &&
           write_full(STDOUT_FILENO, json, len);
}

static unsigned int next_request_id(void) {
    unsigned int id;
    do {
        id = atomic_fetch_add(&g_next_id, 1);
    } while (id == 0);  // 0 is reserved for notices.
    return id;
}

static int do_exchange(unsigned int id, char **datap, size_t *sizep, const char *fmt, ...) {
    *datap = NULL;
    *sizep = 0;
    if (atomic_load(&g_shutting_down)) return -EIO;

    char *jsonbuf = malloc(MAX_MESSAGE_SIZE);
    if (!jsonbuf) return -ENOMEM;
    struct json_out out = JSON_OUT_BUF(jsonbuf, MAX_MESSAGE_SIZE);

    va_list args;
    va_start(args, fmt);
    size_t request_size = (size_t)json_vprintf(&out, fmt, args);
    va_end(args);
    if (request_size > MAX_MESSAGE_SIZE) {
        eprintln("request too big to send (%zu > %zu)", request_size, MAX_MESSAGE_SIZE);
        free(jsonbuf);
        return -EMSGSIZE;
    }
    struct resumedata mydata = {.id = id, .msgpipe = {-1, -1}, .data = NULL, .size = 0};
    if (pipe(mydata.msgpipe) == -1) {
        perror("caracol_tabfs: pipe");
        free(jsonbuf);
        return -EIO;
    }

    pthread_mutex_lock(&write_lock);
    int ok = !atomic_load(&g_shutting_down) && write_frame_locked(jsonbuf, request_size);
    if (ok) {
        struct resumedata **grown = realloc(waiters, (numwaiters + 1) * sizeof(*waiters));
        if (grown) {
            waiters = grown;
            waiters[numwaiters++] = &mydata;
        } else {
            ok = 0;
        }
    }
    pthread_mutex_unlock(&write_lock);
    free(jsonbuf);

    if (!ok) {
        close(mydata.msgpipe[0]);
        close(mydata.msgpipe[1]);
        shutdown_fs(EXIT_OK);
        return -EIO;
    }

    char c;
    int woke = read_full(mydata.msgpipe[0], &c, 1);
    close(mydata.msgpipe[0]);
    close(mydata.msgpipe[1]);
    if (!woke || mydata.data == NULL) return -EIO;

    int err;
    if (json_scanf(mydata.data, (int)mydata.size, "{error: %d}", &err) == 1) {
        free(mydata.data);
        return err > 0 ? -err : -EIO;
    }

    *datap = mydata.data;
    *sizep = mydata.size;
    return 0;
}

// Wakes every waiting FUSE thread with no data (-> EIO).
static void fail_all_waiters(void) {
    pthread_mutex_lock(&write_lock);
    for (size_t i = 0; i < numwaiters; i++) {
        char c = '!';
        waiters[i]->data = NULL;
        write_full(waiters[i]->msgpipe[1], &c, 1);
    }
    numwaiters = 0;
    pthread_mutex_unlock(&write_lock);
}

// 1 while `path` is a mount point. getfsstat(MNT_NOWAIT) does not talk to the
// NFS server, so it cannot hang on a dead mount. `path` must already be resolved.
static int still_mounted(const char *path) {
    int n = getfsstat(NULL, 0, MNT_NOWAIT);
    if (n <= 0) return 0;
    struct statfs *list = calloc((size_t)n, sizeof(*list));
    if (!list) return 0;
    n = getfsstat(list, n * (int)sizeof(*list), MNT_NOWAIT);
    int found = 0;
    for (int i = 0; i < n; i++) {
        if (strcmp(list[i].f_mntonname, path) == 0) found = 1;
    }
    free(list);
    return found;
}

// Resolves the mount point into g_real_mountpoint without touching the mount point itself
// (on a dead mount that could hang): realpath of the parent plus the last name.
static int resolve_mountpoint(const char *path) {
    char copy[PATH_MAX];
    if (strlen(path) >= sizeof(copy)) return -1;
    strcpy(copy, path);
    size_t len = strlen(copy);
    while (len > 1 && copy[len - 1] == '/') copy[--len] = '\0';
    char *slash = strrchr(copy, '/');
    const char *name = slash + 1;
    if (!*name || !strcmp(name, ".") || !strcmp(name, "..")) return -1;
    char parent[PATH_MAX], real_parent[PATH_MAX];
    if (slash == copy) strcpy(parent, "/");
    else { *slash = '\0'; strcpy(parent, copy); }
    if (!realpath(parent, real_parent)) return -1;
    int n = snprintf(g_real_mountpoint, sizeof(g_real_mountpoint), "%s%s%s", real_parent,
                     strcmp(real_parent, "/") ? "/" : "", name);
    return n > 0 && (size_t)n < sizeof(g_real_mountpoint) ? 0 : -1;
}

// Never exits while the mount is alive: a process that exits with a busy mount leaves a dead
// mount that only root can clear. Plain unmount(2) (no MNT_FORCE) is allowed for the user who
// mounted, and works while the NFS server (go-nfsv4) is alive; it returns EBUSY while a
// shell has its cwd in the mount or Finder shows it. So retry every second, for as long as
// it takes. Pending and new requests already get EIO (g_shutting_down).
static void *unmount_main(void *ud) {
    (void)ud;
    int fallback_done = 0;
    for (int tries = 0; still_mounted(g_real_mountpoint); tries++) {
        if (unmount(g_real_mountpoint, 0) == 0) {
            if (g_fuse) fuse_exit(g_fuse);  // wake fuse_loop_mt if the library does not
            break;
        }
        int err = errno;
        if (err != EBUSY && !fallback_done) {
            // FUSE-T's own unmount: it runs `umount -f` in the server, so it only works for
            // a root caller, and it can block. Once, as a last resort.
            eprintln("unmount(%s): %s; trying fuse_unmount", g_real_mountpoint, strerror(err));
            fallback_done = 1;
            fuse_unmount(g_mountpoint, g_chan);
        } else if (tries % 10 == 0) {
            eprintln("%s is busy or cannot be unmounted (%s); retrying every second. "
                     "Close shells or Finder windows that use it.",
                     g_real_mountpoint, strerror(err));
        }
        sleep(1);
    }
    // Unmounted. Give the main thread 10 s to return from fuse_loop_mt; then it is safe to exit.
    sleep(10);
    _exit(atomic_load(&g_exit_code));
}

// Starts the unmount thread once. Safe from any thread, more than once. Runs on a thread of
// its own: the caller may be a FUSE thread, and the unmount needs the other FUSE threads to
// answer the NFS client.
static void begin_unmount_once(void) {
    if (atomic_exchange(&g_unmount_started, 1)) return;
    pthread_t unmounter;
    if (pthread_create(&unmounter, NULL, unmount_main, NULL) != 0) {
        eprintln("pthread_create (unmounter) failed; unmounting in this thread");
        unmount_main(NULL);
    }
    pthread_detach(unmounter);
}

// Starts the end of the process: fail pending requests, unmount, so that
// fuse_loop_mt returns. Safe to call from any thread, more than once.
static void shutdown_fs(int exit_code) {
    if (atomic_exchange(&g_shutting_down, 1)) return;
    atomic_store(&g_exit_code, exit_code);
    fail_all_waiters();

    if (atomic_load(&g_mounted)) {
        begin_unmount_once();
    } else if (!atomic_load(&g_mounting)) {
        _exit(exit_code);  // nothing mounted and no mount under way
    }
    // else: main() sees g_shutting_down when fuse_mount returns and unmounts.
}

static void *reader_main(void *ud) {
    (void)ud;
    for (;;) {
        uint32_t size_4bytes;
        if (!read_full(STDIN_FILENO, &size_4bytes, sizeof(size_4bytes))) break;
        size_t insize = size_4bytes;
        if (insize == 0 || insize > MAX_MESSAGE_SIZE) {
            eprintln("bad frame length %zu from browser", insize);
            shutdown_fs(EXIT_BAD_PEER);
            return NULL;
        }

        char *data = malloc(insize);
        if (!data || !read_full(STDIN_FILENO, data, insize)) {
            free(data);
            break;
        }

        unsigned int id;
        if (json_scanf(data, (int)insize, "{id: %u}", &id) != 1) {
            eprintln("bad frame from browser (no id)");
            free(data);
            shutdown_fs(EXIT_BAD_PEER);
            return NULL;
        }

        pthread_mutex_lock(&write_lock);
        int found = 0;
        size_t i = numwaiters;
        while (i-- > 0) {
            if (waiters[i]->id == id) {
                char c = '!';
                waiters[i]->data = data;
                waiters[i]->size = insize;
                write_full(waiters[i]->msgpipe[1], &c, 1);
                memmove(&waiters[i], &waiters[i + 1], (numwaiters - (i + 1)) * sizeof(*waiters));
                numwaiters -= 1;
                found = 1;
                break;
            }
        }
        pthread_mutex_unlock(&write_lock);
        if (!found) {
            eprintln("response for unknown request %u, ignored", id);
            free(data);
        }
    }
    // stdin closed: the browser is gone.
    shutdown_fs(EXIT_OK);
    return NULL;
}

static void *signal_main(void *ud) {
    sigset_t *set = ud;
    int sig = 0;
    sigwait(set, &sig);
    eprintln("signal %d, unmounting", sig);
    shutdown_fs(EXIT_OK);
    return NULL;
}

static int count_fmt_args(const char *s) {
    int cnt = 0;
    for (; *s; s++) {
        if (*s == '%') {
            if (*(s + 1) != '%') cnt++;
            else s++;
        }
    }
    return cnt;
}

#define exchange_json(datap, sizep, keys_fmt, ...)                                   \
    do {                                                                             \
        unsigned int id = next_request_id();                                         \
        int req_rv = do_exchange(id, datap, sizep, "{id: %u, " keys_fmt "}", id,     \
                                 ##__VA_ARGS__);                                     \
        if (req_rv != 0) return req_rv;                                              \
    } while (0)

#define parse_and_free_response(data, size, keys_fmt, ...)                           \
    do {                                                                             \
        if (*keys_fmt == '\0') {                                                     \
            free(data);                                                              \
            data = NULL;                                                             \
        } else {                                                                     \
            int num_expected = count_fmt_args(keys_fmt);                             \
            int num_scanned = json_scanf(data, (int)size, "{" keys_fmt "}",          \
                                         ##__VA_ARGS__);                             \
            free(data);                                                              \
            data = NULL;                                                             \
            if (num_scanned != num_expected) {                                       \
                eprintln("%s: could only parse %d of %d keys", __func__,             \
                         num_scanned, num_expected);                                 \
                return -EIO;                                                         \
            }                                                                        \
        }                                                                            \
    } while (0)

static int tabfs_getattr(const char *path, struct stat *stbuf) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q", "getattr", path);

    // Optional key; scanned before parse_and_free_response frees the reply.
    long long mtime_ms = 0;
    if (json_scanf(rdata, (int)rsize, "{st_mtime_ms: %lld}", &mtime_ms) != 1) mtime_ms = 0;

    int mode = 0, nlink = 0, size = 0;
    parse_and_free_response(rdata, rsize, "st_mode: %d, st_nlink: %d, st_size: %d",
                            &mode, &nlink, &size);

    int64_t ns = change_time_ns(path, mtime_ms);
    struct timespec ts = {.tv_sec = (time_t)(ns / 1000000000LL), .tv_nsec = (long)(ns % 1000000000LL)};
    memset(stbuf, 0, sizeof(struct stat));
    stbuf->st_mode = (mode_t)mode;
    stbuf->st_nlink = (nlink_t)nlink;
    stbuf->st_size = size;
    stbuf->st_uid = getuid();
    stbuf->st_gid = getgid();
    stbuf->st_atimespec = ts;
    stbuf->st_mtimespec = ts;
    stbuf->st_ctimespec = ts;
    return 0;
}

static int tabfs_readlink(const char *path, char *buf, size_t size) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q", "readlink", path);

    char *scan_buf = NULL;
    int scan_len = 0;
    parse_and_free_response(rdata, rsize, "buf: %V", &scan_buf, &scan_len);

    // fuse.h: "If the linkname is too long to fit in the buffer, it should be truncated."
    if (size == 0) {
        free(scan_buf);
        return -EINVAL;
    }
    if ((size_t)scan_len >= size) scan_len = (int)size - 1;
    memcpy(buf, scan_buf, (size_t)scan_len);
    buf[scan_len] = '\0';
    free(scan_buf);
    return 0;
}

static int tabfs_open(const char *path, struct fuse_file_info *fi) {
    char *data;
    size_t size;
    exchange_json(&data, &size, "op: %Q, path: %Q, flags: %d", "open", path, fi->flags);

    long long fh = 0;
    parse_and_free_response(data, size, "fh: %lld", &fh);
    fi->fh = (uint64_t)fh;
    // Content is generated; do not let the kernel keep stale pages.
    fi->direct_io = 1;
    return 0;
}

// One read request of at most MAX_IO_CHUNK bytes. Returns bytes read or -errno.
static int read_chunk(const char *path, char *buf, size_t size, off_t offset,
                      struct fuse_file_info *fi) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, size: %d, offset: %lld, fh: %llu, flags: %d",
                  "read", path, (int)size, (long long)offset, (unsigned long long)fi->fh,
                  fi->flags);

    char *scan_buf = NULL;
    int scan_len = 0;
    parse_and_free_response(rdata, rsize, "buf: %V", &scan_buf, &scan_len);

    if ((size_t)scan_len > size) scan_len = (int)size;
    memcpy(buf, scan_buf, (size_t)scan_len);
    free(scan_buf);
    return scan_len;
}

static int tabfs_read(const char *path, char *buf, size_t size, off_t offset,
                      struct fuse_file_info *fi) {
    size_t done = 0;
    while (done < size) {
        size_t want = size - done;
        if (want > MAX_IO_CHUNK) want = MAX_IO_CHUNK;
        int got = read_chunk(path, buf + done, want, offset + (off_t)done, fi);
        if (got < 0) return done > 0 ? (int)done : got;
        done += (size_t)got;
        if ((size_t)got < want) break;  // End of file.
    }
    return (int)done;
}

static int write_chunk(const char *path, const char *data, size_t size, off_t offset,
                       struct fuse_file_info *fi) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, buf: %V, offset: %lld, fh: %llu, flags: %d",
                  "write", path, data, (int)size, (long long)offset, (unsigned long long)fi->fh,
                  fi->flags);

    int ret = 0;
    parse_and_free_response(rdata, rsize, "size: %d", &ret);
    if (ret > 0) note_change(path);
    return ret;
}

static int tabfs_write(const char *path, const char *data, size_t size, off_t offset,
                       struct fuse_file_info *fi) {
    size_t done = 0;
    while (done < size) {
        size_t chunk = size - done;
        if (chunk > MAX_IO_CHUNK) chunk = MAX_IO_CHUNK;
        int put = write_chunk(path, data + done, chunk, offset + (off_t)done, fi);
        if (put < 0) return done > 0 ? (int)done : put;
        done += (size_t)put;
        if ((size_t)put < chunk) break;
    }
    return (int)done;
}

static int tabfs_release(const char *path, struct fuse_file_info *fi) {
    char *data;
    size_t size;
    exchange_json(&data, &size, "op: %Q, path: %Q, fh: %llu", "release", path,
                  (unsigned long long)fi->fh);
    parse_and_free_response(data, size, "");
    return 0;
}

static int tabfs_opendir(const char *path, struct fuse_file_info *fi) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, flags: %d", "opendir", path, fi->flags);

    long long fh = 0;
    parse_and_free_response(rdata, rsize, "fh: %lld", &fh);
    fi->fh = (uint64_t)fh;
    return 0;
}

static int tabfs_readdir(const char *path, void *buf, fuse_fill_dir_t filler, off_t offset,
                         struct fuse_file_info *fi) {
    (void)fi;
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, offset: %lld", "readdir", path,
                  (long long)offset);

    struct json_token t;
    for (int i = 0; json_scanf_array_elem(rdata, (int)rsize, ".entries", i, &t) > 0; i++) {
        if (t.type != JSON_TYPE_STRING) continue;
        // A name is at most 255 bytes; escaped it is at most 6 * 255 = 1530 bytes of JSON.
        // The browser's data never sizes a stack buffer.
        char entry[1531];
        if (t.len > 1530) continue;
        int n = json_unescape(t.ptr, t.len, entry, 1530);
        if (n <= 0 || n > 255) continue;
        entry[n] = '\0';
        if (strchr(entry, '/') || strlen(entry) != (size_t)n) continue;
        if (filler(buf, entry, NULL, 0)) break;
    }

    parse_and_free_response(rdata, rsize, "");
    return 0;
}

static int tabfs_releasedir(const char *path, struct fuse_file_info *fi) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, fh: %llu", "releasedir", path,
                  (unsigned long long)fi->fh);
    parse_and_free_response(rdata, rsize, "");
    return 0;
}

static int tabfs_truncate(const char *path, off_t size) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, size: %lld", "truncate", path,
                  (long long)size);
    parse_and_free_response(rdata, rsize, "");
    note_change(path);
    return 0;
}

static int tabfs_unlink(const char *path) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q", "unlink", path);
    parse_and_free_response(rdata, rsize, "");
    note_change(path);
    return 0;
}

static int tabfs_mkdir(const char *path, mode_t mode) {
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, mode: %d", "mkdir", path, (int)mode);
    parse_and_free_response(rdata, rsize, "");
    note_change(path);
    return 0;
}

static int tabfs_mknod(const char *path, mode_t mode, dev_t rdev) {
    (void)rdev;
    char *rdata;
    size_t rsize;
    exchange_json(&rdata, &rsize, "op: %Q, path: %Q, mode: %d", "mknod", path, (int)mode);
    parse_and_free_response(rdata, rsize, "");
    note_change(path);
    return 0;
}

// Answered locally (protocol §4.5).
// FUSE-T has no kernel fallback from create to mknod + open (FUSE 2.6 did that), so shell
// redirection, touch and cp need a real create. Same two exchanges as mknod then open.
static int tabfs_create(const char *path, mode_t mode, struct fuse_file_info *fi) {
    unsigned int id = next_request_id();
    char *data;
    size_t size;
    int rv = do_exchange(id, &data, &size, "{id: %u, op: %Q, path: %Q, mode: %d}", id, "mknod",
                         path, (int)mode);
    if (rv == 0) {
        free(data);
        note_change(path);
    } else if (rv != -EEXIST || (fi->flags & O_EXCL)) {
        return rv;
    }
    return tabfs_open(path, fi);
}

// close(2) and fsync(2). An older browser answers ENOSYS: nothing to flush, no error.
static int tabfs_flush(const char *path, struct fuse_file_info *fi) {
    unsigned int id = next_request_id();
    char *data;
    size_t size;
    int rv = do_exchange(id, &data, &size, "{id: %u, op: %Q, path: %Q, fh: %llu}", id, "flush",
                         path, (unsigned long long)fi->fh);
    if (rv == 0) {
        free(data);
        // The browser may apply a write at flush: a writable open ends with a new time.
        if ((fi->flags & O_ACCMODE) != O_RDONLY) note_change(path);
        return 0;
    }
    return rv == -ENOSYS ? 0 : rv;
}

static int tabfs_fsync(const char *path, int datasync, struct fuse_file_info *fi) {
    (void)datasync;
    return tabfs_flush(path, fi);
}

static int tabfs_ftruncate(const char *path, off_t size, struct fuse_file_info *fi) {
    (void)fi;
    return tabfs_truncate(path, size);
}

static int tabfs_utimens(const char *path, const struct timespec tv[2]) {
    (void)path;
    (void)tv;
    return 0;
}
static int tabfs_chmod(const char *path, mode_t mode) {
    (void)path;
    (void)mode;
    return 0;
}
static int tabfs_chown(const char *path, uid_t uid, gid_t gid) {
    (void)path;
    // Succeed when nothing changes (cp, install); other owners stay ENOTSUP (contract 4.5).
    if ((uid == (uid_t)-1 || uid == getuid()) && (gid == (gid_t)-1 || gid == getgid())) return 0;
    return -ENOTSUP;
}
static int tabfs_rename(const char *from, const char *to) {
    (void)from;
    (void)to;
    return -ENOTSUP;
}
static int tabfs_rmdir(const char *path) {
    (void)path;
    return -ENOTSUP;
}
static int tabfs_getxattr(const char *path, const char *name, char *value, size_t size,
                          uint32_t position) {
    (void)path;
    (void)name;
    (void)value;
    (void)size;
    (void)position;
    return -ENOTSUP;
}
static int tabfs_setxattr(const char *path, const char *name, const char *value, size_t size,
                          int flags, uint32_t position) {
    (void)path;
    (void)name;
    (void)value;
    (void)size;
    (void)flags;
    (void)position;
    return -ENOTSUP;
}
static int tabfs_listxattr(const char *path, char *list, size_t size) {
    (void)path;
    (void)list;
    (void)size;
    return 0;  // No attributes.
}
static int tabfs_removexattr(const char *path, const char *name) {
    (void)path;
    (void)name;
    return -ENOTSUP;
}

static void *tabfs_init(struct fuse_conn_info *conn) {
    (void)conn;
    char json[PATH_MAX * 2 + 64];
    struct json_out out = JSON_OUT_BUF(json, sizeof(json));
    int len = json_printf(&out, "{id: %u, op: %Q, path: %Q}", 0, "mounted", g_mountpoint);
    if (len > 0 && (size_t)len < sizeof(json)) {
        pthread_mutex_lock(&write_lock);
        write_frame_locked(json, (size_t)len);
        pthread_mutex_unlock(&write_lock);
    }
    eprintln("mounted at %s", g_mountpoint);
    return NULL;
}

static const struct fuse_operations tabfs_oper = {
    .init = tabfs_init,
    .getattr = tabfs_getattr,
    .readlink = tabfs_readlink,

    .open = tabfs_open,
    .read = tabfs_read,
    .write = tabfs_write,
    .release = tabfs_release,

    .opendir = tabfs_opendir,
    .readdir = tabfs_readdir,
    .releasedir = tabfs_releasedir,

    .truncate = tabfs_truncate,
    .unlink = tabfs_unlink,

    .mkdir = tabfs_mkdir,
    .mknod = tabfs_mknod,
    .create = tabfs_create,
    .flush = tabfs_flush,
    .fsync = tabfs_fsync,
    .ftruncate = tabfs_ftruncate,

    .utimens = tabfs_utimens,
    .chmod = tabfs_chmod,
    .chown = tabfs_chown,
    .rename = tabfs_rename,
    .rmdir = tabfs_rmdir,
    .getxattr = tabfs_getxattr,
    .setxattr = tabfs_setxattr,
    .listxattr = tabfs_listxattr,
    .removexattr = tabfs_removexattr,
};

int main(int argc, char **argv) {
    setvbuf(stderr, NULL, _IONBF, 0);
    if (argc != 2 || argv[1][0] != '/') {
        fprintf(stderr, "usage: caracol_tabfs <absolute-mount-point>\n"
                        "Speaks the TabFS protocol on stdin/stdout; exits when stdin closes.\n");
        return EXIT_USAGE;
    }
    g_mountpoint = argv[1];
    g_mount_time = time(NULL);
    g_floor_ns = (int64_t)g_mount_time * 1000000000LL;
    g_last_ns = g_floor_ns;

    if (resolve_mountpoint(g_mountpoint) != 0) {
        eprintln("cannot resolve the folder that holds %s: %s", g_mountpoint, strerror(errno));
        return EXIT_MOUNT_FAILED;
    }
    if (still_mounted(g_real_mountpoint)) {
        eprintln("%s is already a mount point (a stale or live mount); not mounting over it. "
                 "Unmount it first (a dead FUSE-T mount needs `sudo umount -f`).",
                 g_real_mountpoint);
        return EXIT_MOUNT_FAILED;
    }
    if (mkdir(g_mountpoint, 0700) != 0 && errno != EEXIST) {
        eprintln("mkdir %s: %s", g_mountpoint, strerror(errno));
        return EXIT_MOUNT_FAILED;
    }

    // A dead browser must not kill us with SIGPIPE; a failed write ends us cleanly.
    signal(SIGPIPE, SIG_IGN);

    // Block the stop signals in every thread; signal_main takes them with sigwait.
    static sigset_t stop_signals;
    sigemptyset(&stop_signals);
    sigaddset(&stop_signals, SIGTERM);
    sigaddset(&stop_signals, SIGINT);
    sigaddset(&stop_signals, SIGHUP);
    pthread_sigmask(SIG_BLOCK, &stop_signals, NULL);

    pthread_t thread;
    int err = pthread_create(&thread, NULL, reader_main, NULL);
    if (err == 0) {
        pthread_detach(thread);
        err = pthread_create(&thread, NULL, signal_main, &stop_signals);
    }
    if (err != 0) {
        eprintln("pthread_create: %s", strerror(err));
        return 1;
    }
    pthread_detach(thread);

    char *fuse_argv[] = {
        argv[0],
        "-odirect_io",
#if defined(CARACOL_BACKEND_FUSET)
        // Sizes and listings change all the time. FUSE-T's noattrcache does NOT help: it makes
        // the mount option "noacc" (a typo for "noac") and drops attrcache-timeout.
        // attrcache-timeout=1 becomes mount_nfs "actimeo=1": the NFS client revalidates
        // attributes every second. Checked live in test/test.sh. See FUSE-T-NOTES.md.
        "-oattrcache-timeout=1",
#elif defined(CARACOL_BACKEND_MACFUSE)
        // macFUSE, FSKit backend (no kernel extension). On macOS 15 FSKit only mounts "local"
        // volumes (module macfuse-local); macOS 26 and later also mount the plain module.
        // FSKit keeps its own attribute and name caches that nothing can invalidate, so the
        // timeouts are short and D3's change times carry the rest. See MACFUSE-NOTES.md.
        "-obackend=fskit",
        "-olocal",
        "-ovolname=Caracol",
        "-oattr_timeout=1",
        "-oentry_timeout=0",
        "-onegative_timeout=0",
        "-odaemon_timeout=15",
        "-onoappledouble",
        "-onoapplexattr",
#else
#error define CARACOL_BACKEND_FUSET or CARACOL_BACKEND_MACFUSE (see Makefile)
#endif
        NULL,
        NULL,
    };
    int nargs = 0;
    while (fuse_argv[nargs]) nargs++;
    // Extra mount options, e.g. "backend=smb" (only for experiments). Note that listen_addr
    // breaks a FUSE-T mount: the server moves but mount_nfs keeps port 52100.
    char extra_opt[256];
    const char *extra = getenv("CARACOL_TABFS_FUSE_OPT");
    if (extra && *extra) {
        snprintf(extra_opt, sizeof(extra_opt), "-o%s", extra);
        fuse_argv[nargs++] = extra_opt;
    }
    struct fuse_args args = FUSE_ARGS_INIT(nargs, fuse_argv);

    atomic_store(&g_mounting, 1);
    g_chan = fuse_mount(g_mountpoint, &args);
    if (!g_chan) {
        eprintln("mount at %s failed", g_mountpoint);
        return EXIT_MOUNT_FAILED;
    }
    atomic_store(&g_mounted, 1);
    atomic_store(&g_mounting, 0);
    struct fuse *fuse = fuse_new(g_chan, &args, &tabfs_oper, sizeof(tabfs_oper), NULL);
    g_fuse = fuse;
    if (!fuse) {
        eprintln("fuse_new failed");
        atomic_store(&g_exit_code, EXIT_MOUNT_FAILED);
        atomic_store(&g_shutting_down, 1);
        begin_unmount_once();
        while (still_mounted(g_real_mountpoint)) usleep(100 * 1000);
        return EXIT_MOUNT_FAILED;
    }
    if (atomic_load(&g_shutting_down)) begin_unmount_once();  // stop signal during the mount

    int rv = fuse_loop_mt(fuse);
    if (!atomic_exchange(&g_shutting_down, 1)) {
        eprintln("loop ended (%d): unmounted from outside", rv);
        fail_all_waiters();
    }
    begin_unmount_once();
    fuse_destroy(fuse);
    fuse_opt_free_args(&args);
    // Stay alive until the mount is gone, however long that takes.
    while (still_mounted(g_real_mountpoint)) usleep(100 * 1000);
    return atomic_load(&g_exit_code);
}
