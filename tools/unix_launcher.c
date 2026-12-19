#define _XOPEN_SOURCE 700
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

int main(int argc, char **argv) {
    char executable[PATH_MAX];
    char path[PATH_MAX];
    char python[PATH_MAX];
    char app[PATH_MAX];
#ifdef __APPLE__
    uint32_t size = sizeof executable;
    if (_NSGetExecutablePath(executable, &size) != 0) {
        return 1;
    }
    const char *resources = "../Resources";
#else
    ssize_t size = readlink("/proc/self/exe", executable, sizeof executable - 1);
    if (size < 0 || size >= (ssize_t)sizeof executable - 1) {
        return 1;
    }
    executable[size] = '\0';
    const char *resources = ".";
#endif
    if (realpath(executable, path) == NULL) {
        return 1;
    }
    char *last_slash = strrchr(path, '/');
    if (last_slash == NULL) {
        return 1;
    }
    *last_slash = '\0';
    if (snprintf(app, sizeof app, "%s/%s/app", path, resources) >= (int)sizeof app ||
        snprintf(python, sizeof python, "%s/%s/runtime/bin/python3", path, resources) >= (int)sizeof python) {
        return 1;
    }
    if (chdir(app) != 0) {
        perror("Could not open the CM1B package");
        return 1;
    }
    char **command = calloc((size_t)argc + 7, sizeof *command);
    if (command == NULL) {
        return 1;
    }
    command[0] = python;
    command[1] = "-EsB";
    command[2] = "-X";
    command[3] = "utf8";
    command[4] = "-m";
    command[5] = "cm1b_install.desktop";
    for (int i = 1; i < argc; ++i) {
        command[i + 5] = argv[i];
    }
    execv(python, command);
    perror("Could not launch the CM1B runtime");
    free(command);
    return 1;
}
