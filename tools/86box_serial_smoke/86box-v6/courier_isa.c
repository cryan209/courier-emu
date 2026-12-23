/* CourierEmu internal ISA PnP modem adapter.
 * The original courier worker handles AT commands and modulation. This card
 * models only the TL16PNP550A-like host UART and PnP resource assignment.
 * USR0009/USR0101 are documented IDs in the original 3Com MDMIDSDL.INF.
 * The resource choices are a compatible reconstruction, NOT a dump of the
 * 2805 EEPROM. The card is opt-in; no ordinary COM port is replaced.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <86box/86box.h>
#include <86box/device.h>
#include <86box/timer.h>
#include <86box/machine.h>
#include <86box/isapnp.h>
#include <86box/serial.h>

#define COURIER_SLOT (SERIAL_MAX - 1)
int courier_isa_model;

typedef struct {
    serial_t *uart;
    void *card;
    uint8_t rom[192];
} courier_isa_t;

/* Use separate dependent functions so address and IRQ stay paired. */
#define COM_RESOURCE(priority, lo, hi, irqmask) \
    0x31, priority, 0x47, 0x01, lo, hi, lo, hi, 0x08, 0x08, \
    0x23, irqmask, 0x00, 0x01
static const uint8_t courier_rom_template[] = {
    /* USR0009, serial 1, checksum supplied by the PnP engine. */
    0x56, 0x72, 0x00, 0x09, 0x01, 0, 0, 0, 0,
    0x0a, 0x10, 0x10,
    0x82, 0x1b, 0x00, 'U','S','R','o','b','o','t','i','c','s',' ',
    'C','o','u','r','i','e','r',' ','I','N','T',' ','P','n','P',' ',
    /* LDN 0: USR0009; analog modem compatible ID from stock serial PnP.
       PNP0500 is a PosDup ID in the INF, not a compatible modem ID. */
    0x15, 0x56, 0x72, 0x00, 0x09, 0x01,
    0x1c, 0x41, 0xd0, 0xc1, 0x07,
    COM_RESOURCE(0, 0xf8, 0x02, 0x08),
    COM_RESOURCE(1, 0xf8, 0x03, 0x10),
    COM_RESOURCE(1, 0xe8, 0x03, 0x10),
    COM_RESOURCE(1, 0xe8, 0x02, 0x08),
    /* Additional alternatives observed in the Courier I-Modem ISA ROM. */
    COM_RESOURCE(2, 0xe8, 0x03, 0xa8),
    COM_RESOURCE(2, 0xe8, 0x02, 0xb0),
    0x38, 0x79, 0x00
};
#undef COM_RESOURCE

static void courier_config_changed(uint8_t ld, isapnp_device_config_t *config, void *priv)
{
    courier_isa_t *dev = priv;
    if (ld != 0)
        return;
    uint16_t base = config->io[0].base;
    uint8_t irq = config->irq[0].irq;
    /* No decode until activation and legal resources have been selected. */
    if (!config->activate || !((base == 0x2f8 && irq == 3) ||
                               (base == 0x3f8 && irq == 4) ||
                               (base == 0x3e8 && (irq == 3 || irq == 4 || irq == 5 || irq == 7)) ||
                               (base == 0x2e8 && (irq == 3 || irq == 4 || irq == 5 || irq == 7)))) {
        base = 0;
        irq = 0xff;
    }
    serial_pnp_set_resources(dev->uart, base, irq);
    pclog("Courier ISA PnP: LDN %u activate %u mapped %04X IRQ %u\n", ld,
          config->activate, base, irq);
}

static void *courier_init(const device_t *info)
{
    (void) info;
    courier_isa_t *dev = calloc(1, sizeof(*dev));
    if (!dev)
        return NULL;
    /* Slot 8 is reserved, not one of the user-selectable legacy COMs.
       An incompatible machine owning it is rejected before this call. */
    com_ports[COURIER_SLOT].enabled = 1;
    com_ports[COURIER_SLOT].device = char_get_from_internal_name("courier", DEVICE_COM);
    serial_set_next_inst(COURIER_SLOT);
    dev->uart = device_add_inst(&ns16550_device, COURIER_SLOT + 1);
    serial_set_next_inst(COURIER_SLOT);
    if (!dev->uart) {
        memset(&com_ports[COURIER_SLOT], 0, sizeof(serial_port_t));
        free(dev);
        return NULL;
    }
    serial_pnp_set_resources(dev->uart, 0, 0xff);
    memcpy(dev->rom, courier_rom_template, sizeof(courier_rom_template));
    dev->rom[2] = (uint8_t) (courier_isa_model >> 8);
    dev->rom[3] = (uint8_t) courier_isa_model;
    /* Logical ID after the 27-byte ANSI name tag. */
    dev->rom[12 + 3 + 27 + 3] = dev->rom[2];
    dev->rom[12 + 3 + 27 + 4] = dev->rom[3];
    dev->card = isapnp_add_card(dev->rom, sizeof(courier_rom_template),
                               courier_config_changed, NULL, NULL, NULL, dev);
    pclog("Courier ISA PnP: USR%04X registered, UART slot %d\n",
          courier_isa_model, COURIER_SLOT + 1);
    return dev;
}

static void courier_close(void *priv)
{
    /* UART and PnP engine are separately registered devices and close first. */
    memset(&com_ports[COURIER_SLOT], 0, sizeof(serial_port_t));
    free(priv);
}

static void courier_reset(void *priv)
{
    courier_isa_t *dev = priv;
    isapnp_reset_card(dev->card);
}

static const device_t courier_internal_device = {
    .name = "USRobotics Courier ISA PnP (CourierEmu)",
    .internal_name = "courier_isa",
    .flags = DEVICE_ISA,
    .init = courier_init,
    .close = courier_close,
    .reset = courier_reset
};

void courier_isa_init(void)
{
    if (!courier_isa_model)
        return;
    if (!machine_has_bus(machine, MACHINE_BUS_ISA) || com_ports[COURIER_SLOT].serial) {
        pclog("Courier ISA PnP: machine has no free ISA UART slot; skipped\n");
        return;
    }
    if (!char_get_from_internal_name("courier", DEVICE_COM)) {
        pclog("Courier ISA PnP: CourierEmu character backend unavailable; skipped\n");
        return;
    }
    device_add(&courier_internal_device);
}
