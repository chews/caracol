// Unit test for change_time.h (D3). No FUSE, no mount.
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/param.h>
#include <time.h>

#include "../change_time.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)

int main(void) {
    int64_t mount_ns = (int64_t)time(NULL) * 1000000000LL;
    g_floor_ns = mount_ns;
    g_last_ns = mount_ns;

    // Untouched path: the mount time, stable across calls.
    CHECK(change_time_ns("/a/b.txt", 0) == mount_ns);
    CHECK(change_time_ns("/a/b.txt", 0) == change_time_ns("/a/b.txt", 0));

    // A change gives a later time, for the path and its parent, not for a sibling.
    note_change("/a/b.txt");
    int64_t t1 = change_time_ns("/a/b.txt", 0);
    CHECK(t1 > mount_ns);
    CHECK(change_time_ns("/a", 0) >= t1);
    CHECK(change_time_ns("/a/c.txt", 0) == mount_ns);
    CHECK(change_time_ns("/a/b.txt", 0) == t1);  // stable until the next change

    // Two changes in one clock tick still differ.
    note_change("/a/b.txt");
    int64_t t2 = change_time_ns("/a/b.txt", 0);
    CHECK(t2 > t1);

    // Top-level file: the parent is "/".
    note_change("/new.txt");
    CHECK(change_time_ns("/", 0) > mount_ns);

    // The browser's time wins when larger, loses when smaller, never moves time back.
    CHECK(change_time_ns("/x", (mount_ns / 1000000) + 5000) == (mount_ns / 1000000 + 5000) * 1000000);
    CHECK(change_time_ns("/x", 1) == mount_ns);
    CHECK(change_time_ns("/x", -7) == mount_ns);
    CHECK(change_time_ns("/x", INT64_MAX) == mount_ns);  // absurd value ignored

    // A full table raises the floor for every path: no stale hit after eviction.
    int64_t before = change_time_ns("/never", 0);
    for (int i = 0; i < CHANGE_SLOTS + 8; i++) {
        char p[64];
        snprintf(p, sizeof(p), "/d%d/f", i);
        note_change(p);
    }
    CHECK(change_time_ns("/never", 0) > before);
    CHECK(change_time_ns("/a/b.txt", 0) >= t2);  // never goes back

    printf(fails ? "change_time_test: %d FAILED\n" : "change_time_test: ok\n", fails);
    return fails != 0;
}
