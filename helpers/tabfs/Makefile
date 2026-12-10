# caracol_tabfs: TabFS mount helper. One source file, two FUSE libraries (pick with BACKEND):
#
#   make                       BACKEND=fuse-t (default): FUSE-T, loopback NFS server
#   make STATIC=1              fuse-t, static link to libfuse-t.a (for bundling in the signed app)
#   make BACKEND=macfuse       caracol_tabfs_macfuse: macFUSE libfuse.2.dylib; the mount option
#                              -o backend=fskit picks the FSKit backend (no kernel extension).
#                              Dynamic only: macFUSE ships no static libfuse 2.
#
# The output is caracol_tabfs (fuse-t) or caracol_tabfs_macfuse (macfuse), so both can sit in
# the app's Helpers/ folder. scripts/build.sh (BUILD_FUSE=1) runs:
#   make STATIC=1 caracol_tabfs
#   make BACKEND=macfuse caracol_tabfs_macfuse
#   make unit                  unit test of the change times (no FUSE, no mount; safe)
#   make test                  mount test against the fake browser peer (fuse-t only; needs a
#                              mount window, see docs/MANUAL.md, "The FUSE warning")
#   make smoke-macfuse         the one-mount smoke test for BACKEND=macfuse (test/smoke_macfuse.sh)
#
# Never mix them: FUSE-T headers with macFUSE's library (or the reverse) compile and then fail
# at run time. `make check-link` prints the linked libraries and fails on a wrong one.

BACKEND ?= fuse-t
ifeq ($(BACKEND),macfuse)
OUT     ?= caracol_tabfs_macfuse
else
OUT     ?= caracol_tabfs
endif
MINOS   ?= 13.0

FUSET_ROOT := /Library/Application Support/fuse-t
FUSET_INC  := $(FUSET_ROOT)/include/fuse
FUSET_LIB  := /usr/local/lib

# macFUSE 5.x: headers are the files in /usr/local/include/fuse (that folder also holds a
# symlink "fuse" into FUSE-T's headers; -I of the folder itself picks macFUSE's fuse.h).
MACFUSE_INC := /usr/local/include/fuse
MACFUSE_LIB := /usr/local/lib/libfuse.2.dylib

CFLAGS ?= -O2
CFLAGS += -DFUSE_USE_VERSION=26 -D_FILE_OFFSET_BITS=64 -D_DARWIN_USE_64_BIT_INODE \
          -Wall -Wextra -Wno-unused-result -Wno-unused-parameter -g \
          -arch arm64 -mmacosx-version-min=$(MINOS)

ifeq ($(BACKEND),fuse-t)
CFLAGS += -DCARACOL_BACKEND_FUSET -I"$(FUSET_INC)"
ifeq ($(STATIC),1)
LIBS = "$(FUSET_LIB)/libfuse-t.a" -liconv -framework CoreFoundation -framework DiskArbitration
else
LIBS = -L$(FUSET_LIB) -Wl,-rpath,$(FUSET_LIB) -lfuse-t
endif
else ifeq ($(BACKEND),macfuse)
ifeq ($(STATIC),1)
$(error BACKEND=macfuse cannot be linked statically: macFUSE ships only libfuse.2.dylib)
endif
CFLAGS += -DCARACOL_BACKEND_MACFUSE -I"$(MACFUSE_INC)"
LIBS = "$(MACFUSE_LIB)"
else
$(error BACKEND must be fuse-t or macfuse)
endif

all: $(OUT)

# Always rebuilt: the binary depends on BACKEND and STATIC, which make cannot see.
$(OUT):
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ caracol_tabfs.c $(LIBS)

check-link:
	@otool -L $(OUT)
ifeq ($(BACKEND),fuse-t)
	@otool -L $(OUT) | grep -q -E "libfuse-t|DiskArbitration" && ! otool -L $(OUT) | grep -q -E "libfuse\.2|libfuse3"
else
	@otool -L $(OUT) | grep -q "libfuse\.2\.dylib" && ! otool -L $(OUT) | grep -q -E "libfuse-t|libfuse3"
endif
	@echo "link ok ($(BACKEND))"

test: caracol_tabfs
	./test/test.sh

unit: 
	$(CC) -Wall -Wextra -o test/change_time_test test/change_time_test.c
	./test/change_time_test
	rm -f test/change_time_test

smoke-macfuse:
	$(MAKE) BACKEND=macfuse
	./test/smoke_macfuse.sh

clean:
	rm -rf caracol_tabfs caracol_tabfs.dSYM caracol_tabfs_macfuse caracol_tabfs_macfuse.dSYM

.PHONY: all $(OUT) test unit clean check-link smoke-macfuse
