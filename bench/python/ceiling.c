/* The fastest server this benchmark can measure, for limit.py.
 *
 *     ceiling WORKERS PORT SPIN_NS RESPONSE_FILE
 *
 * Forks WORKERS processes that share PORT (SO_REUSEPORT). Each runs one epoll loop that reads, counts
 * the requests that ended ("\r\n\r\n"), busy-waits SPIN_NS nanoseconds for each, and writes the bytes
 * of RESPONSE_FILE once per request. No parsing, no allocation, no framework: what is left is the
 * kernel and the load generator. Only for GET requests without a body on loopback; never for real use.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void spin(long ns) {
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    do clock_gettime(CLOCK_MONOTONIC, &b);
    while ((b.tv_sec - a.tv_sec) * 1000000000L + b.tv_nsec - a.tv_nsec < ns);
}

int main(int argc, char **argv) {
    if (argc != 5) { fprintf(stderr, "usage: ceiling WORKERS PORT SPIN_NS RESPONSE_FILE\n"); return 2; }
    int workers = atoi(argv[1]), port = atoi(argv[2]), one = 1;
    long spin_ns = atol(argv[3]);
    static char resp[1 << 16], in[1 << 16], out[1 << 20];
    FILE *f = fopen(argv[4], "rb");
    if (!f) { perror(argv[4]); return 1; }
    size_t rlen = fread(resp, 1, sizeof resp, f);
    fclose(f);
    for (int w = 1; w < workers; w++) if (fork() == 0) break;
    int ls = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    setsockopt(ls, SOL_SOCKET, SO_REUSEPORT, &one, sizeof one);
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    if (bind(ls, (struct sockaddr *)&a, sizeof a) || listen(ls, 4096)) { perror("bind"); return 1; }
    int ep = epoll_create1(0);
    struct epoll_event ev = {.events = EPOLLIN, .data.fd = ls}, evs[256];
    epoll_ctl(ep, EPOLL_CTL_ADD, ls, &ev);
    for (;;) {
        int n = epoll_wait(ep, evs, 256, -1);
        for (int i = 0; i < n; i++) {
            int fd = evs[i].data.fd;
            if (fd == ls) {
                for (int c; (c = accept4(ls, 0, 0, SOCK_NONBLOCK)) >= 0;) {
                    setsockopt(c, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
                    struct epoll_event e = {.events = EPOLLIN, .data.fd = c};
                    epoll_ctl(ep, EPOLL_CTL_ADD, c, &e);
                }
                continue;
            }
            ssize_t r = read(fd, in, sizeof in);
            if (r <= 0) { close(fd); continue; }
            size_t len = 0;
            for (ssize_t k = 3; k < r; k++)
                if (in[k] == '\n' && in[k - 1] == '\r' && in[k - 2] == '\n' && in[k - 3] == '\r' && len + rlen <= sizeof out) {
                    if (spin_ns) spin(spin_ns);
                    memcpy(out + len, resp, rlen);
                    len += rlen;
                }
            if (len && write(fd, out, len) < 0) close(fd);
        }
    }
}
