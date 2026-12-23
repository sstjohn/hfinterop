// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Sample clock for an unmodified TNC, preloaded beside it: time, waits, random numbers and
// host ports come from the station worker, and one thread runs at a time.

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <linux/futex.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#define NS 1000000000LL
#define NEVER INT64_MAX
#define MONOTONIC_BASE (1000 * NS)
#define REALTIME_BASE (1767225600LL * NS)
#define SPIN_LIMIT 50000000

static int host[2] = {-1, -1}, port;
static uint64_t seed;

static void fault(const char *what)
{
    dprintf(2, "ardop2 clock: %s\n", what);
    _exit(70);
}

static int environment(const char *name)
{
    const char *value = getenv(name);
    if (!value || !*value) fault(name);
    return atoi(value);
}

static void begin_ports(void)
{
    host[0] = environment("HFINTEROP_ARDOP2_COMMAND");
    host[1] = environment("HFINTEROP_ARDOP2_DATA");
    port = environment("HFINTEROP_ARDOP2_PORT");
    const char *value = getenv("HFINTEROP_ARDOP2_SEED");
    if (!value) fault("HFINTEROP_ARDOP2_SEED");
    seed = strtoull(value, NULL, 10);
    unsetenv("LD_PRELOAD");
}

#ifdef NATIVE_TIME

__attribute__((constructor)) static void begin(void) { begin_ports(); }
static void me(void) { }

#else

enum { RUNNABLE, WAITING, DONE };

struct thread {
    struct thread *next;
    int id, state, turn, timed_out;
    int64_t due;
    const void *object;
    struct pollfd *fds;
    nfds_t count;
    uint64_t order;
    pthread_t handle;
    void *(*start)(void *);
    void *argument, *result;
};

static struct thread first = {.due = NEVER};
static struct thread *threads = &first;
static __thread struct thread *self;
static int64_t now, horizon;
static uint64_t orders;
static int identifiers, control = -1, reads;
static int (*real_create)(pthread_t *, const pthread_attr_t *, void *(*)(void *), void *);
static int (*real_join)(pthread_t, void **);

__attribute__((constructor)) static void begin(void)
{
    if (self) return;
    self = &first;
    real_create = dlsym(RTLD_NEXT, "pthread_create");
    real_join = dlsym(RTLD_NEXT, "pthread_join");
    if (!real_create || !real_join) fault("missing thread functions");
    control = environment("HFINTEROP_ARDOP2_CONTROL");
    begin_ports();
}

static struct thread *me(void)
{
    if (!self) begin();
    return self;
}

static void exchange(int64_t due)
{
    int64_t message[2] = {now, due};
    if (write(control, message, sizeof message) != sizeof message) _exit(0);
    int64_t grant;
    char *at = (char *)&grant;
    size_t left = sizeof grant;
    while (left) {
        ssize_t n = read(control, at, left);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) _exit(0);
        at += n; left -= n;
    }
    if (grant < 0) _exit(0);
    if (grant < horizon) fault("clock moved backwards");
    horizon = grant;
}

static void ready(struct thread *t)
{
    t->state = RUNNABLE;
    t->object = NULL;
    t->due = NEVER;
    t->order = ++orders;
}

static int descriptors(struct thread *t)
{
    struct timespec zero = {0};
    int n = syscall(SYS_ppoll, t->fds, t->count, &zero, NULL, 0);
    return n;
}

static struct thread *choose(void)
{
    for (;;) {
        struct thread *best = NULL;
        for (struct thread *t = threads; t; t = t->next)
            if (t->state == RUNNABLE && (!best || t->order < best->order)) best = t;
        if (best) return best;
        int woke = 0;
        for (struct thread *t = threads; t; t = t->next)
            if (t->state == WAITING && t->fds && descriptors(t) != 0) { ready(t); woke = 1; }
        if (woke) continue;
        int64_t due = NEVER;
        for (struct thread *t = threads; t; t = t->next)
            if (t->state == WAITING && t->due < due) due = t->due;
        if (due <= horizon) {
            if (due > now) now = due;
            for (struct thread *t = threads; t; t = t->next)
                if (t->state == WAITING && t->due <= now) { t->timed_out = 1; ready(t); }
            continue;
        }
        now = horizon;
        exchange(due);
    }
}

static void pass(struct thread *t)
{
    __atomic_store_n(&t->turn, 1, __ATOMIC_RELEASE);
    syscall(SYS_futex, &t->turn, FUTEX_WAKE_PRIVATE, 1, NULL, NULL, 0);
}

static void take(struct thread *t)
{
    while (!__atomic_exchange_n(&t->turn, 0, __ATOMIC_ACQUIRE))
        syscall(SYS_futex, &t->turn, FUTEX_WAIT_PRIVATE, 0, NULL, NULL, 0);
}

static int wait_for(const void *object, int64_t due)
{
    struct thread *t = me();
    reads = 0;
    t->state = WAITING;
    t->order = ++orders;
    t->object = object;
    t->due = due;
    t->timed_out = 0;
    struct thread *next = choose();
    if (next != t) { pass(next); take(t); }
    return t->timed_out;
}

static void wake(const void *object, int all)
{
    for (;;) {
        struct thread *best = NULL;
        for (struct thread *t = threads; t; t = t->next)
            if (t->state == WAITING && t->object == object && (!best || t->order < best->order)) best = t;
        if (!best) return;
        ready(best);
        if (!all) return;
    }
}

static int64_t reading(clockid_t clock)
{
    me();
    if (++reads > SPIN_LIMIT) fault("the program polls the clock without waiting");
    return now + (clock == CLOCK_REALTIME || clock == CLOCK_REALTIME_COARSE ? REALTIME_BASE : MONOTONIC_BASE);
}

int clock_gettime(clockid_t clock, struct timespec *out)
{
    int64_t t = reading(clock);
    out->tv_sec = t / NS; out->tv_nsec = t % NS;
    return 0;
}

int gettimeofday(struct timeval *restrict out, void *restrict zone)
{
    (void)zone;
    int64_t t = reading(CLOCK_REALTIME);
    out->tv_sec = t / NS; out->tv_usec = t % NS / 1000;
    return 0;
}

time_t time(time_t *out)
{
    time_t t = reading(CLOCK_REALTIME) / NS;
    if (out) *out = t;
    return t;
}

int64_t _ZNSt6chrono3_V212steady_clock3nowEv(void) { return reading(CLOCK_MONOTONIC); }
int64_t _ZNSt6chrono3_V212system_clock3nowEv(void) { return reading(CLOCK_REALTIME); }

static int64_t after(int64_t duration)
{
    me();
    if (duration < 0) duration = 0;
    return duration > NEVER - now ? NEVER : now + duration;
}

static int64_t moment(clockid_t clock, const struct timespec *t)
{
    int64_t base = clock == CLOCK_REALTIME ? REALTIME_BASE : MONOTONIC_BASE;
    if (t->tv_sec >= NEVER / NS - 1) return NEVER;
    return t->tv_sec * NS + t->tv_nsec - base;
}

int nanosleep(const struct timespec *t, struct timespec *left)
{
    (void)left;
    wait_for(NULL, after(t->tv_sec >= NEVER / NS - 1 ? NEVER : t->tv_sec * NS + t->tv_nsec));
    return 0;
}

int clock_nanosleep(clockid_t clock, int flags, const struct timespec *t, struct timespec *left)
{
    if (!(flags & TIMER_ABSTIME)) return nanosleep(t, left);
    wait_for(NULL, moment(clock, t));
    return 0;
}

int usleep(useconds_t t) { wait_for(NULL, after((int64_t)t * 1000)); return 0; }
unsigned sleep(unsigned t) { wait_for(NULL, after((int64_t)t * NS)); return 0; }

int poll(struct pollfd *fds, nfds_t count, int timeout)
{
    struct thread *t = me();
    t->fds = fds; t->count = count;
    int n = descriptors(t);
    if (!n && timeout) {
        wait_for(NULL, timeout < 0 ? NEVER : after(timeout * 1000000LL));
        n = descriptors(t);
    }
    t->fds = NULL;
    return n;
}

struct mutex { int locked; int depth; struct thread *owner; int kind; };
_Static_assert(offsetof(struct mutex, kind) == 16, "mutex kind offset");

int pthread_mutex_init(pthread_mutex_t *m, const pthread_mutexattr_t *a)
{
    int kind = 0;
    if (a) pthread_mutexattr_gettype(a, &kind);
    memset(m, 0, sizeof *m);
    ((struct mutex *)m)->kind = kind;
    return 0;
}

int pthread_mutex_destroy(pthread_mutex_t *m) { (void)m; return 0; }

int pthread_mutex_trylock(pthread_mutex_t *p)
{
    struct mutex *m = (struct mutex *)p;
    struct thread *t = me();
    if (m->locked && !(m->owner == t && (m->kind & 3) == PTHREAD_MUTEX_RECURSIVE)) return EBUSY;
    m->locked = 1; m->owner = t; m->depth++;
    return 0;
}

int pthread_mutex_lock(pthread_mutex_t *p)
{
    while (pthread_mutex_trylock(p)) wait_for(p, NEVER);
    return 0;
}

int pthread_mutex_unlock(pthread_mutex_t *p)
{
    struct mutex *m = (struct mutex *)p;
    if (!m->locked || m->owner != me()) fault("mutex released by another thread");
    if (--m->depth) return 0;
    m->locked = 0; m->owner = NULL;
    wake(p, 0);
    return 0;
}

int pthread_cond_init(pthread_cond_t *c, const pthread_condattr_t *a) { (void)a; memset(c, 0, sizeof *c); return 0; }
int pthread_cond_destroy(pthread_cond_t *c) { (void)c; return 0; }
int pthread_cond_signal(pthread_cond_t *c) { me(); wake(c, 0); return 0; }
int pthread_cond_broadcast(pthread_cond_t *c) { me(); wake(c, 1); return 0; }

static int condition(pthread_cond_t *c, pthread_mutex_t *m, int64_t due)
{
    pthread_mutex_unlock(m);
    int late = wait_for(c, due);
    pthread_mutex_lock(m);
    return late ? ETIMEDOUT : 0;
}

int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m) { return condition(c, m, NEVER); }
int pthread_cond_clockwait(pthread_cond_t *c, pthread_mutex_t *m, clockid_t clock, const struct timespec *t)
{
    return condition(c, m, moment(clock, t));
}
int pthread_cond_timedwait(pthread_cond_t *c, pthread_mutex_t *m, const struct timespec *t)
{
    return condition(c, m, moment(CLOCK_REALTIME, t));
}

static void *run(void *argument)
{
    struct thread *t = self = argument;
    take(t);
    t->result = t->start(t->argument);
    t->state = DONE;
    wake(t, 1);
    pass(choose());
    return t->result;
}

int pthread_create(pthread_t *out, const pthread_attr_t *a, void *(*start)(void *), void *argument)
{
    me();
    struct thread *t = calloc(1, sizeof *t), **end = &threads;
    if (!t) return EAGAIN;
    t->id = ++identifiers; t->start = start; t->argument = argument;
    int error = real_create(&t->handle, a, run, t);
    if (error) { free(t); return error; }
    ready(t);
    while (*end) end = &(*end)->next;
    *end = t;
    *out = t->handle;
    return 0;
}

int pthread_join(pthread_t handle, void **result)
{
    struct thread *t = threads;
    while (t && (t == &first || !pthread_equal(t->handle, handle))) t = t->next;
    if (!t) return ESRCH;
    while (t->state != DONE) wait_for(t, NEVER);
    int error = real_join(handle, result);
    for (struct thread **at = &threads; *at; at = &(*at)->next)
        if (*at == t) { *at = t->next; free(t); break; }
    return error;
}

#endif

static struct { int used, port, peer; } sockets[1024];

static int known(int fd) { return fd >= 0 && fd < 1024 && sockets[fd].used; }

int socket(int domain, int type, int protocol)
{
    (void)type; (void)protocol;
    int pair[2];
    if (domain != AF_INET || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair)) { errno = EPERM; return -1; }
    if (pair[0] >= 1024) fault("descriptor range");
    sockets[pair[0]].used = 1; sockets[pair[0]].peer = pair[1];
    return pair[0];
}

int bind(int fd, const struct sockaddr *address, socklen_t size)
{
    if (!known(fd) || size < sizeof(struct sockaddr_in)) { errno = EPERM; return -1; }
    int value = ntohs(((const struct sockaddr_in *)address)->sin_port);
    if (value != port && value != port + 1) { errno = EPERM; return -1; }
    sockets[fd].port = value;
    return 0;
}

int listen(int fd, int backlog)
{
    (void)backlog;
    if (!known(fd) || !sockets[fd].port) { errno = EPERM; return -1; }
    return write(sockets[fd].peer, "", 1) == 1 ? 0 : -1;
}

int accept(int fd, struct sockaddr *address, socklen_t *size)
{
    char one;
    (void)address; (void)size;
    if (!known(fd)) { errno = EPERM; return -1; }
    if (read(fd, &one, 1) != 1) { errno = EAGAIN; return -1; }
    int *end = &host[sockets[fd].port - port], out = *end;
    *end = -1;
    if (out < 0) errno = EAGAIN;
    return out;
}

int getsockname(int fd, struct sockaddr *restrict address, socklen_t *restrict size)
{
    if (!known(fd)) { errno = EPERM; return -1; }
    struct sockaddr_in value = {.sin_family = AF_INET, .sin_port = htons(sockets[fd].port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    memcpy(address, &value, *size < sizeof value ? *size : sizeof value);
    *size = sizeof value;
    return 0;
}

int setsockopt(int fd, int level, int name, const void *value, socklen_t size)
{
    (void)fd; (void)level; (void)name; (void)value; (void)size;
    return 0;
}

int connect(int fd, const struct sockaddr *address, socklen_t size)
{
    (void)fd; (void)address; (void)size;
    errno = EPERM;
    return -1;
}

static uint64_t draw(void)
{
    me();
    uint64_t z = seed += 0x9e3779b97f4a7c15ULL;
    z = (z ^ z >> 30) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ z >> 27) * 0x94d049bb133111ebULL;
    return z ^ z >> 31;
}

unsigned _ZNSt13random_device9_M_getvalEv(void *device) { (void)device; return draw() >> 32; }

ssize_t getrandom(void *out, size_t size, unsigned flags)
{
    (void)flags;
    for (size_t i = 0; i < size; i++) ((unsigned char *)out)[i] = draw() >> 56;
    return size;
}
