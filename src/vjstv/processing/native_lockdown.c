/* Trusted ELF startup shim. Install a kernel policy before FFmpeg sees media. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <sched.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <string.h>
#include <unistd.h>

#define ALLOW 0x7fff0000U
#define ERRNO_ACTION(code) (0x00050000U | (code))
#define TSYNC 4
#define MASKED_EQ 7
#define EQ 4

struct argument_comparison {
    unsigned int argument;
    int operator;
    uint64_t mask;
    uint64_t value;
};

static const char *allowed[] = {
    "read", "write", "readv", "writev", "pread64", "pwrite64", "lseek", "fstat",
    "fcntl", "ftruncate", "close", "dup", "dup2", "dup3",
    "brk", "mmap", "mprotect", "munmap", "mremap", "madvise",
    "clock_gettime", "clock_nanosleep", "nanosleep", "gettimeofday",
    "futex", "sched_yield", "sched_getaffinity", "getpid", "gettid",
    "rt_sigaction", "rt_sigprocmask", "rt_sigreturn", "sigaltstack",
    "set_robust_list", "get_robust_list", "rseq",
    "getrandom", "getrusage", "times", "getuid", "geteuid",
    "exit", "exit_group",
};

static int number(const char *variable) {
    char *end;
    const char *value = getenv(variable);
    long parsed = value ? strtol(value, &end, 10) : -1;
    if (parsed < 3 || parsed > 65535 || *end != '\0')
        _exit(125);
    return (int)parsed;
}

static void attach_media(int channel) {
    char kind;
    struct iovec payload = {&kind, 1};
    union {
        struct cmsghdr align;
        char data[CMSG_SPACE(2 * sizeof(int))];
    } control;
    struct msghdr message = {
        .msg_iov = &payload, .msg_iovlen = 1,
        .msg_control = control.data, .msg_controllen = sizeof(control.data),
    };
    if (recvmsg(channel, &message, MSG_CMSG_CLOEXEC) != 1 ||
        (message.msg_flags & (MSG_TRUNC | MSG_CTRUNC)) || (kind != 'I' && kind != 'B'))
        _exit(125);
    unsigned int count = kind == 'B' ? 2 : 1;
    struct cmsghdr *entry = CMSG_FIRSTHDR(&message);
    if (!entry || entry->cmsg_level != SOL_SOCKET || entry->cmsg_type != SCM_RIGHTS ||
        entry->cmsg_len != CMSG_LEN(count * sizeof(int)) || CMSG_NXTHDR(&message, entry))
        _exit(125);
    int files[2];
    memcpy(files, CMSG_DATA(entry), count * sizeof(int));
    for (unsigned int index = 0; index < count; ++index) {
        if (dup2(files[index], (int)index) < 0)
            _exit(125);
        close(files[index]);
    }
    close(channel);
}

__attribute__((constructor))
static void lock_media_process(void) {
    int readiness = number("VJSTV_READY_FD");
    int preload = number("VJSTV_LOCKDOWN_FD");
    int channel = number("VJSTV_MEDIA_CHANNEL");
    void *lib = dlopen("libseccomp.so.2", RTLD_NOW | RTLD_LOCAL);
    if (!lib || prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0)
        _exit(125);
    void *(*init)(uint32_t) = dlsym(lib, "seccomp_init");
    int (*resolve)(const char *) = dlsym(lib, "seccomp_syscall_resolve_name");
    int (*attr)(void *, int, uint32_t) = dlsym(lib, "seccomp_attr_set");
    int (*rule)(void *, uint32_t, int, unsigned, const struct argument_comparison *) =
        dlsym(lib, "seccomp_rule_add_array");
    int (*load)(void *) = dlsym(lib, "seccomp_load");
    void (*release)(void *) = dlsym(lib, "seccomp_release");
    if (!init || !resolve || !attr || !rule || !load || !release)
        _exit(125);
    void *ctx = init(ERRNO_ACTION(EPERM));
    if (!ctx || attr(ctx, TSYNC, 1) != 0)
        _exit(125);

    for (unsigned int i = 0; i < sizeof(allowed) / sizeof(*allowed); ++i) {
        int syscall = resolve(allowed[i]);
        if (syscall >= 0 && rule(ctx, ALLOW, syscall, 0, NULL) != 0)
            _exit(125);
    }
    /* glibc can fall back to clone. Only threads in this process may be created. */
    struct argument_comparison thread = {0, MASKED_EQ, CLONE_THREAD, CLONE_THREAD};
    struct argument_comparison receive = {0, EQ, (uint64_t)channel, 0};
    int clone3 = resolve("clone3");
    if (rule(ctx, ALLOW, resolve("clone"), 1, &thread) != 0 ||
        rule(ctx, ALLOW, resolve("recvmsg"), 1, &receive) != 0 ||
        (clone3 >= 0 && rule(ctx, ERRNO_ACTION(ENOSYS), clone3, 0, NULL) != 0))
        _exit(125);
    close(preload);
    unsetenv("LD_PRELOAD");
    unsetenv("VJSTV_LOCKDOWN_FD");
    unsetenv("VJSTV_READY_FD");
    unsetenv("VJSTV_MEDIA_CHANNEL");
    if (load(ctx) != 0)
        _exit(125);
    release(ctx);
    if (write(readiness, "R", 1) != 1)
        _exit(125);
    close(readiness);
    attach_media(channel);
}
