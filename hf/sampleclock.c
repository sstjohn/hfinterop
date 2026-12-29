/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* L1 driven by an external sample clock, in place of l1/oss.c.

   The controlling process connects to hfkernel's PF_UNIX socket and speaks
   the upstream hfapp protocol, plus two frames of its own:

     HFKIT_STEP   9001  client sends N native-endian int16 RX samples at
                        8 kHz; hfkernel replies with a STEP frame carrying the
                        N TX samples for the same span.
     HFKIT_CLOCK  9002  hfkernel stamps the upstream frames that follow with
                        the native sample index (uint32, network order) at
                        which they were produced.
     HFKIT_TX     9003  after each fragment, the TX already fixed for the
                        next one: keyed (int32, l1_output_samples' result),
                        microseconds from its start to the next TX slot
                        (int32, l1_fsk_next_tx_event, clamped; 0 while a slot
                        is on air), both network order, then FRAG native-endian
                        int16 samples. A client can therefore hand out the
                        next fragment's TX before supplying its RX.

   io_process() runs commands and L1 itself, one frame at a time, in place of
   upstream's select() loop. Samples are processed in 64-sample fragments,
   the upstream OSS cadence, so results do not depend on how the host slices
   its blocks. l1_time_t advances 125 us per sample from the fragment at
   which L1 started. TX runs one fragment ahead of RX: the TX for fragment
   k+1 is generated once fragment k has been received and L2 has answered
   it, which is what a full-duplex card's output queue does. The FSK
   correlators read backward from each sample, so every fragment is handed
   over behind the L1CORR_LEN samples that preceded it.

   After each upstream command and each L1 call the driver waits until L2
   has collected every retired request and blocked again in
   l1_fsk_wait_request(), so the requests it issues next are always in place
   before the clock moves on. */
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <syslog.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include "fskl1.h"
#include "main.h"
#include "oss.h"
#include "sampleclock.h"

#define FRAG 64
#define TINC (1000000 / SAMPLE_RATE)
#define HFKIT_STEP 9001
#define HFKIT_CLOCK 9002
#define HFKIT_TX 9003
#define MAX_FRAME 65536

/* ---- L2 handshake ---------------------------------------------------- */

static pthread_cond_t quiet = PTHREAD_COND_INITIALIZER;
static int l2_alive, l2_running;
static __thread int l2_waiting;

int sc_l2_wait(pthread_cond_t *cond, pthread_mutex_t *mutex)
{
	int ret;

	l2_waiting = 1;
	l2_running--;
	pthread_cond_broadcast(&quiet);
	ret = pthread_cond_wait(cond, mutex);
	l2_running++;
	l2_waiting = 0;
	return ret;
}

/* Runs on return and on cancellation. A thread cancelled inside the wait
   was already counted as blocked. */
static void l2_gone(void *unused)
{
	(void)unused;
	pthread_mutex_lock(&l1mutex);
	if (!l2_waiting)
		l2_running--;
	l2_alive--;
	pthread_cond_broadcast(&quiet);
	pthread_mutex_unlock(&l1mutex);
}

static void *l2_main(void *routine)
{
	void *ret;

	pthread_cleanup_push(l2_gone, NULL);
	ret = ((void *(*)(void *))routine)(NULL);
	pthread_cleanup_pop(1);
	return ret;
}

/* start_l2_thread() always passes a NULL argument. */
int sc_l2_create(pthread_t *thread, const pthread_attr_t *attr,
		 void *(*routine)(void *), void *arg)
{
	(void)arg;
	pthread_mutex_lock(&l1mutex);
	l2_alive++;
	l2_running++;
	pthread_mutex_unlock(&l1mutex);
	return pthread_create(thread, attr, l2_main, (void *)routine);
}

static void settle(void)
{
	pthread_mutex_lock(&l1mutex);
	while (l2_running > 0 || (l2_alive > 0 && sc_retired_pending()))
		pthread_cond_wait(&quiet, &l1mutex);
	pthread_mutex_unlock(&l1mutex);
}

/* ---- socket ------------------------------------------------------------ */

static void write_all(int fd, const void *buf, size_t len)
{
	const unsigned char *p = buf;
	ssize_t n;

	while (len > 0) {
		if ((n = write(fd, p, len)) < 0) {
			if (errno == EINTR)
				continue;
			errstr(SEV_FATAL, "write");
		}
		p += n;
		len -= n;
	}
}

static int read_all(int fd, void *buf, size_t len)
{
	unsigned char *p = buf;
	ssize_t n;

	while (len > 0) {
		if ((n = read(fd, p, len)) < 0) {
			if (errno == EINTR)
				continue;
			errstr(SEV_FATAL, "read");
		}
		if (n == 0)
			return 0;
		p += n;
		len -= n;
	}
	return 1;
}

static void write_frame(int fd, uint32_t type, const void *data, uint32_t len)
{
	static const unsigned char pad[3];
	struct hfapp_msg_hdr hdr = { htonl(type), htonl(len), 0 };

	write_all(fd, &hdr, sizeof(hdr));
	write_all(fd, data, len);
	write_all(fd, pad, HFAPP_MSG_ALIGN(len) - len);
}

/* ---- clock ------------------------------------------------------------- */

static int app = -1;
static unsigned long frags, epoch;
static short rx[L1CORR_LEN + FRAG], tx[FRAG];
static unsigned int fill;

/* Upstream frames already sit framed in msg.c's ring; pass them through
   behind a stamp of where the clock stood when they were produced. */
static void publish(void)
{
	unsigned char buf[4096];
	unsigned int n = sc_take_output(buf, sizeof(buf));
	uint32_t at;

	if (!n)
		return;
	at = htonl(frags * FRAG);
	write_frame(app, HFKIT_CLOCK, &at, sizeof(at));
	do
		write_all(app, buf, n);
	while ((n = sc_take_output(buf, sizeof(buf))));
}

static void announce(int keyed, long next)
{
	struct {
		uint32_t keyed, next;
		short pcm[FRAG];
	} msg;

	msg.keyed = htonl(keyed);
	msg.next = htonl((uint32_t)(int32_t)(next > INT32_MAX ? INT32_MAX : next < INT32_MIN ? INT32_MIN : next));
	memcpy(msg.pcm, tx, sizeof(tx));
	write_frame(app, HFKIT_TX, &msg, sizeof(msg));
}

static void fragment(void)
{
	l1_time_t t = (frags - epoch) * FRAG * TINC;
	int keyed = 0;
	long next = LONG_MAX;

	if (fsk_l1_loop_running) {
		l1_input_samples(t, TINC, rx + L1CORR_LEN, FRAG);
		settle();
		next = l1_fsk_next_tx_event(t + FRAG * TINC);
		if (!(keyed = l1_output_samples(t + FRAG * TINC, TINC, tx, FRAG)))
			memset(tx, 0, sizeof(tx));
		settle();
	} else {
		memset(tx, 0, sizeof(tx));
	}
	memmove(rx, rx + FRAG, L1CORR_LEN * sizeof(*rx));
	frags++;
	announce(keyed, next);
	publish();
}

static void step(const short *in, short *out, unsigned int n)
{
	unsigned int i;

	for (i = 0; i < n; i++) {
		rx[L1CORR_LEN + fill] = in[i];
		out[i] = tx[fill];
		if (++fill == FRAG) {
			fill = 0;
			fragment();
		}
	}
}

static void command(struct hfapp_msg *msg)
{
	int running = fsk_l1_loop_running;

	sc_dispatch(msg);
	if (!running && fsk_l1_loop_running)
		epoch = frags;
	settle();
	publish();
}

/* ---- hfkernel entry points -------------------------------------------- */

void *io_process(void *unused)
{
	static union {
		struct hfapp_msg msg;
		unsigned char b[sizeof(struct hfapp_msg_hdr) + MAX_FRAME];
	} in;
	static short out[MAX_FRAME / 2];
	struct sockaddr_un addr = { .sun_family = AF_UNIX };
	unsigned int len;
	int sock;

	(void)unused;
	if ((sock = socket(PF_UNIX, SOCK_STREAM, 0)) < 0)
		errstr(SEV_FATAL, "socket");
	strncpy(addr.sun_path, name_comm, sizeof(addr.sun_path) - 1);
	unlink(addr.sun_path);
	if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)))
		errstr(SEV_FATAL, "bind");
	if (listen(sock, 1))
		errstr(SEV_FATAL, "listen");
	chmod(addr.sun_path, comm_perm);
	if ((app = accept(sock, NULL, NULL)) < 0)
		errstr(SEV_FATAL, "accept");
	close(sock);
	sc_attach(app);

	while (read_all(app, &in.msg.hdr, sizeof(in.msg.hdr))) {
		len = ntohl(in.msg.hdr.len);
		if (len > MAX_FRAME)
			errprintf(SEV_FATAL, "frame of %u bytes\n", len);
		if (!read_all(app, in.b + sizeof(in.msg.hdr), HFAPP_MSG_ALIGN(len)))
			break;
		if (ntohl(in.msg.hdr.type) == HFKIT_STEP) {
			step((const short *)(in.b + sizeof(in.msg.hdr)), out, len / 2);
			write_frame(app, HFKIT_STEP, out, len / 2 * 2);
		} else {
			command(&in.msg);
		}
	}
	exit(0);
}

int probe_oss(const char *name_audio)
{
	(void)name_audio;
	return 1;
}

/* l1_init() starts a driver thread and l1_stop() cancels it; the samples
   themselves move on the io thread, so the thread only waits. */
static void *idle_driver(void)
{
	for (;;)
		pause();
	return NULL;
}

void *oss_fdx_driver(void *name_audio) { (void)name_audio; return idle_driver(); }
void *oss_hdx_driver(void *name_audio) { (void)name_audio; return idle_driver(); }
void *oss_nommap_fdx_driver(void *name_audio) { (void)name_audio; return idle_driver(); }
void *oss_nommap_hdx_driver(void *name_audio) { (void)name_audio; return idle_driver(); }

void oss_prepare_mixer(const char *name_mixer) { (void)name_mixer; }

void l1_set_mixer(unsigned int src, int igain, int ogain)
{
	(void)src; (void)igain; (void)ogain;
}
