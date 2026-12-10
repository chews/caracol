// materialize CMD [ARGS...]: runs CMD with dataless-file materialization on.
// A process with it off gets EDEADLK from a dataless File Provider folder.
#include <stdio.h>
#include <sys/resource.h>
#include <unistd.h>
int main(int argc, char** argv) {
  if (argc < 2) {
    fprintf(stderr, "usage: materialize CMD [ARGS...]\n");
    return 2;
  }
  if (setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES,
                     IOPOL_SCOPE_PROCESS,
                     IOPOL_MATERIALIZE_DATALESS_FILES_ON) != 0) {
    perror("setiopolicy_np");
    return 1;
  }
  execvp(argv[1], argv + 1);
  perror(argv[1]);
  return 127;
}
