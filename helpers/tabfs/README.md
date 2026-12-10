# caracol_tabfs

Mounts a FUSE-T filesystem and forwards every operation as length-prefixed JSON over its
stdin/stdout to the browser (protocol: `docs/contracts/tabfs_protocol.md`).

Derived from `fs/tabfs.c` of [osnr/TabFS](https://github.com/osnr/TabFS) (GPL-3, see `LICENSE`);
`vendor/frozen.*` is Cesanta's Frozen JSON library (Apache-2.0).

    make               # dynamic link to /usr/local/lib/libfuse-t.dylib
    make STATIC=1      # static link to libfuse-t.a (for the app bundle)
    make BACKEND=macfuse OUT=caracol_tabfs_macfuse   # macFUSE + FSKit (see MACFUSE-NOTES.md)
    make unit          # change-time unit test, no mount
    make test          # test/test.sh: mounts against test/fake_peer.py (needs a mount window)
    # test/smoke_macfuse.sh: one-mount smoke test for the macFUSE build (CARACOL_SMOKE_GO=1)

    caracol_tabfs <absolute-mount-point>

Exits (and unmounts) when stdin closes or on SIGTERM/SIGINT/SIGHUP. Run time: FUSE-T 1.2.9
installed (it starts `/usr/local/bin/go-nfsv4`). Never link macFUSE's `libfuse`.
FUSE-T's NFS server starts at port 52100 and takes the next free port, so several mounts can
coexist (see `FUSE-T-NOTES.md`; two live mounts not yet tested). A dead mount that only root can
clear (`sudo umount -f <dir>`) blocks every later mount at the same port.
