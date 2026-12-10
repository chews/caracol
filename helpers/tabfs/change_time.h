// Change times for caracol_tabfs (defect D3), kept in a header so test/change_time_test.c
// can test them without FUSE. Needs <pthread.h>, <stdint.h>, <string.h>, <time.h>,
// <sys/param.h> (PATH_MAX) included first.
#ifndef CARACOL_TABFS_CHANGE_TIME_H_
#define CARACOL_TABFS_CHANGE_TIME_H_

// Change times (defect D3). The NFS and FSKit clients decide from mtime/ctime (and size)
// whether their cached data and attributes are still good. A constant time means "never
// changed", so a read after a write through the mount could return old bytes. So:
//   * a path that this mount changes (write, truncate, create, unlink, mkdir, and the close of
//     a writable file) gets a new time, strictly larger than any given before;
//   * the browser may send `st_mtime_ms` in getattr (ms since the epoch, or any counter that
//     rises when the content changes); the larger of the two is shown;
//   * everything else shows the mount time.
// The table is small. When it is full, the oldest slot is reused and the floor for ALL paths
// rises to now: more cache misses, never a stale hit.
#define CHANGE_SLOTS 64
static struct {
    char path[PATH_MAX];
    int64_t ns;
} g_changed[CHANGE_SLOTS];
static int64_t g_floor_ns;  // set to the mount time at start
static int64_t g_last_ns;
static pthread_mutex_t g_change_lock = PTHREAD_MUTEX_INITIALIZER;

static int64_t wall_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

// Caller holds g_change_lock. Strictly increasing, so two changes in one tick differ.
static int64_t next_change_ns(void) {
    int64_t now = wall_ns();
    g_last_ns = now > g_last_ns ? now : g_last_ns + 1;
    return g_last_ns;
}

static void note_change_one(const char *path) {
    if (strlen(path) >= PATH_MAX) return;
    int64_t ns = next_change_ns();
    int slot = -1, oldest = 0;
    for (int i = 0; i < CHANGE_SLOTS; i++) {
        if (!strcmp(g_changed[i].path, path)) { slot = i; break; }
        if (g_changed[i].ns < g_changed[oldest].ns) oldest = i;
    }
    if (slot < 0) {
        slot = oldest;
        if (g_changed[slot].path[0]) g_floor_ns = ns;  // evicting a live entry
        strcpy(g_changed[slot].path, path);
    }
    g_changed[slot].ns = ns;
}

// A change to `path` also changes its parent directory's listing.
static void note_change(const char *path) {
    pthread_mutex_lock(&g_change_lock);
    note_change_one(path);
    const char *slash = strrchr(path, '/');
    if (slash && slash != path) {
        char parent[PATH_MAX];
        size_t n = (size_t)(slash - path);
        if (n < sizeof(parent)) {
            memcpy(parent, path, n);
            parent[n] = '\0';
            note_change_one(parent);
        }
    } else if (slash == path && path[1]) {
        note_change_one("/");
    }
    pthread_mutex_unlock(&g_change_lock);
}

static int64_t change_time_ns(const char *path, int64_t browser_ms) {
    pthread_mutex_lock(&g_change_lock);
    int64_t ns = g_floor_ns;
    for (int i = 0; i < CHANGE_SLOTS; i++) {
        if (g_changed[i].path[0] && !strcmp(g_changed[i].path, path) && g_changed[i].ns > ns) {
            ns = g_changed[i].ns;
        }
    }
    pthread_mutex_unlock(&g_change_lock);
    if (browser_ms > 0 && browser_ms < INT64_MAX / 1000000 && browser_ms * 1000000 > ns) {
        ns = browser_ms * 1000000;
    }
    return ns;
}

#endif  // CARACOL_TABFS_CHANGE_TIME_H_
