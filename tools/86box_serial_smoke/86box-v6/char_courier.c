/* 86Box local signal-aware CourierEmu serial cable. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <86box/86box.h>
#include <86box/device.h>
#include <86box/char.h>

#define CAP 65536

typedef struct {
    char_port_t *port;
    int fd;
    uint8_t tx[CAP], rx[CAP], status_events[CAP];
    size_t tx_len, rx_len, status_len;
    int tag;
    uint8_t status;
} courier_t;

static void disconnect(courier_t *d)
{
    if (d->fd >= 0) close(d->fd);
    d->fd = -1;
    d->status = 0;
    d->tx_len = d->rx_len = d->status_len = 0;
}

static void flush_tx(courier_t *d)
{
    if (d->fd < 0 || !d->tx_len) return;
#ifdef MSG_NOSIGNAL
    ssize_t n = send(d->fd, d->tx, d->tx_len, MSG_NOSIGNAL);
#else
    ssize_t n = send(d->fd, d->tx, d->tx_len, 0);
#endif
    if (n > 0) {
        d->tx_len -= n;
        memmove(d->tx, d->tx + n, d->tx_len);
    } else if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
        disconnect(d);
    }
}

static int enqueue(courier_t *d, uint8_t tag, uint8_t value)
{
    if (d->fd < 0) return 0;
    if (d->tx_len + 2 > CAP) flush_tx(d);
    if (d->tx_len + 2 > CAP || d->fd < 0) return 0;
    d->tx[d->tx_len++] = tag;
    d->tx[d->tx_len++] = value;
    return 1;
}

static void pump(courier_t *d)
{
    uint8_t buffer[4096];
    flush_tx(d);
    if (d->fd < 0) return;
    size_t room = CAP - (d->rx_len > d->status_len ? d->rx_len : d->status_len);
    if (!room) return;
    size_t max = room > sizeof(buffer)/2 ? sizeof(buffer) : room*2 - 1;
    ssize_t n = recv(d->fd, buffer, max, 0);
    if (n <= 0) {
        if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR))
            disconnect(d);
        return;
    }
    for (ssize_t i = 0; i < n; i++) {
        if (d->tag < 0) d->tag = buffer[i];
        else {
            if (d->tag == 0) d->rx[d->rx_len++] = buffer[i];
            else if (d->tag == 1) d->status_events[d->status_len++] = buffer[i] & 0xf0;
            else { disconnect(d); return; }
            d->tag = -1;
        }
    }
}

static size_t courier_read(uint8_t *buf, size_t len, void *priv)
{
    courier_t *d = priv;
    pump(d);
    if (len > d->rx_len) len = d->rx_len;
    memcpy(buf, d->rx, len);
    d->rx_len -= len;
    memmove(d->rx, d->rx + len, d->rx_len);
    return len;
}

static size_t courier_write(uint8_t *buf, size_t len, void *priv)
{
    courier_t *d = priv;
    size_t n = 0;
    flush_tx(d);
    while (n < len && enqueue(d, 0, buf[n])) n++;
    flush_tx(d);
    return n;
}

static uint32_t courier_status(void *priv)
{
    courier_t *d = priv;
    pump(d);
    if (d->status_len) {
        d->status = d->status_events[0];
        d->status_len--;
        memmove(d->status_events, d->status_events+1, d->status_len);
    }
    return d->fd < 0 ? CHAR_DISCONNECTED : d->status;
}

static void courier_control(uint32_t flags, void *priv)
{
    courier_t *d = priv;
    if (!enqueue(d, 1, flags & (CHAR_COM_DTR|CHAR_COM_RTS|CHAR_COM_BREAK)))
        disconnect(d);
    flush_tx(d);
}

static void courier_config(void *priv)
{
    courier_t *d = priv;
    if (!enqueue(d, 2, d->port->com.data_bits) ||
        !enqueue(d, 3, d->port->com.parity) ||
        !enqueue(d, 4, d->port->com.stop_bits)) { disconnect(d); return; }
    for (int i = 0; i < 4; i++)
        if (!enqueue(d, 5+i, (uint8_t)(d->port->com.baud >> (8*i)))) {
            disconnect(d); return;
        }
    flush_tx(d);
}

static void *courier_init(const device_t *info)
{
    (void) info;
    courier_t *d = calloc(1, sizeof(*d));
    if (!d) return NULL;
    d->fd = -1;
    d->tag = -1;
    d->port = char_attach(0, courier_read, courier_write, courier_status,
                          courier_control, courier_config, d);
    const char *path = device_get_config_string("path");
    struct sockaddr_un addr = {0};
    addr.sun_family = AF_UNIX;
    if (!path || strlen(path) >= sizeof(addr.sun_path)) return d;
    memcpy(addr.sun_path, path, strlen(path)+1);
    d->fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (d->fd < 0) return d;
#ifdef SO_NOSIGPIPE
    int yes = 1;
    setsockopt(d->fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes));
#endif
    if (connect(d->fd, (struct sockaddr *) &addr, sizeof(addr)) < 0 ||
        fcntl(d->fd, F_SETFL, O_NONBLOCK) < 0) {
        disconnect(d);
        return d;
    }
    courier_config(d);
    return d;
}

static void courier_close(void *priv)
{
    courier_t *d = priv;
    disconnect(d);
    free(d);
}

static const device_config_t config[] = {
    {.name="path", .description="CourierEmu socket path", .type=CONFIG_STRING,
     .default_string="/tmp/courier-serial.sock"},
    {.name="", .description="", .type=CONFIG_END}
};

const device_t char_courier_com_device = {
    .name="CourierEmu (COM)", .internal_name="courier",
    .flags=DEVICE_COM|DEVICE_HOTPLUG, .init=courier_init, .close=courier_close,
    .config=config
};
