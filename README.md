# Jura Coffee Machines for Home Assistant

> **Maintained fork** of [AlexxIT/Jura](https://github.com/AlexxIT/Jura) (all credit to AlexxIT). It ships fixes that are not released upstream yet:
>
> - **1.3.1**: until the model is known (first setup), scanners in auto mode are asked for active scans every minute and as soon as the machine advertises, so setup no longer hangs in retry. After power-on the integration keeps trying to connect for up to 90 s, as the machine needs a while before it accepts connections. Make waits up to two minutes for a connection, resends a command that never reached the machine and reports clearly when something went wrong. New diagnostic "In range" binary sensor.
> - **1.3.0**: the machine is found through every Bluetooth scanner, passive proxies included ([#79](https://github.com/AlexxIT/Jura/issues/79)), and connected through an adapter or active proxy that can connect. When the machine is switched on, the integration connects right away instead of up to a minute later. All Bluetooth operations go through one queue (based on [#78](https://github.com/AlexxIT/Jura/pull/78) by PipoCanaja). Bluetooth discovery, German translations, diagnostics, a repair issue when no proxy can connect, and error messages for actions.
> - **1.2.3**: the connection leak of 1.2.2 is fixed ([#74](https://github.com/AlexxIT/Jura/issues/74)): every failed connection loop left a Bluetooth/D-Bus connection open until Home Assistant ran out of file descriptors and crashed. Alerts are read even when reading statistics fails. The integration reconnects when the machine drops the connection instead of logging "Error reading machine status" every minute. Disabled sensors no longer cause warnings ([#76](https://github.com/AlexxIT/Jura/issues/76)).
>
> The fixes are also offered upstream as pull requests. Once they are released there, you can switch back to the original.

[Home Assistant](https://www.home-assistant.io/) custom component to control [Jura Coffee Machines](https://us.jura.com/) via the [Bluetooth module](https://us.jura.com/en/homeproducts/accessories/SmartConnect-Main-72167) (Smart Connect).

Tested with the following coffee machines, but should support others:

- [Jura D4](https://github.com/AlexxIT/Jura/issues/49)
- [Jura E4](https://github.com/AlexxIT/Jura/issues/47)
- [Jura E6](https://github.com/AlexxIT/Jura/issues/13)
- [Jura E8](https://us.jura.com/en/homeproducts/machines/E8-Piano-Black-NAA-15400)
- [Jura ENA8](https://us.jura.com/en/homeproducts/machines/ENA-8-Metropolitan-Black-NA-15281) (with physical buttons)
- [Jura S8](https://github.com/AlexxIT/Jura/issues/20)
- [Jura Z8](https://github.com/AlexxIT/Jura/issues/15)

The model is detected from the Bluetooth advertisement and looked up in the machine files of the J.O.E. app, which cover most machines with a Smart Connect module.

![](demo.png)

## Installation

Requires Home Assistant 2025.3 or newer.

[![](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=kewe87&repository=Jura&category=Integration)

[HACS](https://hacs.xyz/) > Menu > Custom repositories > URL: `kewe87/Jura`, Category: Integration > Add > Install, then restart Home Assistant.

Or manually copy the `jura` folder from the [latest release](https://github.com/kewe87/Jura/releases/latest) to the `custom_components` folder in your config folder.

## Configuration

[![](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=jura)

1. Set up the [Bluetooth](https://www.home-assistant.io/integrations/bluetooth/) integration (adapter and/or proxies).
2. Switch the machine on. Home Assistant discovers it and offers it under Settings > Devices & services. Or add it by hand: Add integration > JURA Coffee Machines and pick the machine.

There is nothing else to configure. If no machine is offered, Home Assistant does not hear one: check that the machine is on, that Bluetooth works (can you connect with the J.O.E. app?) and that an adapter or proxy is close enough.

PIN-protected machines are not supported.

## Bluetooth proxies

The machine allows only **one** Bluetooth connection at a time and needs a connection for everything except being found.

- **Control, statistics and alerts** need a Bluetooth adapter or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) with active connections near the machine. For ESPHome proxies set the Bluetooth scanning mode to *Active* (Settings > Devices & services > ESPHome > proxy > Configure).
- **Passive proxies** (ESPHome in passive mode, Shelly BLU Gateway and similar) only help to find the machine and to tell whether it is in range. They cannot connect. If only passive proxies hear the machine, a repair issue tells you so after a few minutes.
- The machine sends its model only in the scan response, so only actively scanning adapters and proxies see it. Until the model is known (first setup), scanners in *Auto* mode are asked for active scans every minute; after that the integration stores the model and listens passively. Switch the machine on during the first setup.

It is highly recommended to have a good Bluetooth adapter, see the [list](https://www.home-assistant.io/integrations/bluetooth/). Unbranded CSR clones in particular gave unstable control. A proxy based on an M5Stack Atom Lite is known to work.

## Entities

| Entity | Description |
| --- | --- |
| Product (select) | Product to make. The settings below show the defaults of the selected product. |
| Coffee strength, grinder ratio, temperature (select) | Settings of the selected product, if the machine supports them |
| Water amount, milk amount, milk foam amount, bypass, milk break (number) | Settings of the selected product, if the machine supports them |
| Make (button) | Makes the selected product with the chosen settings. Waits up to two minutes for a connection; a command that never reached the machine is sent again, a failed one is not (it may have started the product) |
| Connection (switch) | Connects for two minutes (extended by every use) or disconnects, for example to use the J.O.E. app |
| Connection (binary sensor) | On while Home Assistant holds a Bluetooth connection to the machine, so the machine is ready for commands |
| In range (binary sensor) | On while any scanner, passive ones included, hears the machine. Turns on after power-on before a connection is possible |
| Total products (sensor) | Number of products made |
| *Product* count (sensor) | Number of times a product was made, one per product, disabled by default |
| Alerts (sensor) | `ok` or `alert`, the attribute `active_alerts` lists the alerts |
| Fill water, empty grounds, ... (binary sensors) | Maintenance and service alerts |
| Refresh statistics (button) | Reads statistics and alerts now |
| Signal strength (sensor) | RSSI of the last advertisement, disabled by default |

### Data updates

When the machine shows up again (for example after it was switched on), the integration connects right away and keeps trying for up to 90 seconds, because the machine and its Bluetooth module need a while after power-on before they accept a connection. A script that switches the machine on can wait for the *Connection* binary sensor to turn on before it selects a product and presses *Make*.

Statistics and alerts are read every 60 seconds while the machine is in Bluetooth range, and right away when the machine shows up again (for example when it is switched on). Each read keeps the connection open for two minutes, so with the default interval Home Assistant stays connected while the machine is in range. Turn the connection switch off to use the J.O.E. app. While the machine is out of range nothing is read and its entities are unavailable.

### Example

A script that makes a cappuccino:

```yaml
sequence:
  - action: select.select_option
    target:
      entity_id: select.jura_e8_product
    data:
      option: Cappuccino
  - action: button.press
    target:
      entity_id: button.jura_e8_make
```

Make sure a cup is under the outlet before automating this.

## Known limitations

- PIN-protected machines are not supported.
- Only one Bluetooth connection is possible: while Home Assistant is connected, the J.O.E. app cannot connect, and the other way round.
- The Wi-Fi Connect module is not supported, and there are no plans for it: it would require buying the module, researching the protocol and writing new code. If you want support for your coffee machine, buy a Bluetooth module.

## Troubleshooting

- **Setup waits for the model**: switch the machine on; an adapter or proxy that scans actively (or an ESPHome proxy in *Auto* mode) has to hear it once.
- **The machine is not found**: switch it on and check in the advertisement monitor of the Bluetooth integration that an adapter or proxy hears it (local name `TT214H BlueFrog`).
- **Entities stay unavailable / "No Bluetooth adapter or active proxy that can connect"**: only passive scanners hear the machine, see [Bluetooth proxies](#bluetooth-proxies).
- **"Could not connect"**: the J.O.E. app may be connected, or all connection slots of the proxy are in use.
- Download the diagnostics of the integration entry and enable debug logging for `custom_components.jura` when reporting an issue.

## Removal

Settings > Devices & services > JURA Coffee Machines > ⋮ > Delete. Then remove the repository in HACS or delete the `custom_components/jura` folder.

## Demo

Video with Yandex voice assistant (Alice) and english subtitles:

[![](https://img.youtube.com/vi/NzvDjmDLbJE/mqdefault.jpg)](https://www.youtube.com/watch?v=NzvDjmDLbJE)

## Useful links

- https://lunarius.fe80.eu/blog/tag/bluetooth.html
- https://github.com/Jutta-Proto/protocol-cpp
- https://github.com/Jutta-Proto/protocol-bt-cpp
- https://github.com/franfrancisco9/Jura-Python-BT
