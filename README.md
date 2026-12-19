# Samsung TV Local

A minimal Home Assistant integration that switches a Samsung TV (Tizen, 2016 and later) locally and without the Samsung cloud, with a state you can trust. Most TVs get a switch; The Frame gets a media player that also knows art mode and its inputs.

Until 1.3.0 it was called *Samsung TV Power*. Its internal name is still `samsung_tv_power`, so nothing has to be set up again.

## Any TV: a switch

- **State**: every half second it reads `PowerState` from the TV's own API (`http://<tv>:8001/api/v2/`): `on` is on, `standby` is off. A TV that was on and stops answering stays on for 10 seconds and then becomes *unknown*, never *off* (that may be the network). A TV that was off and does not answer is off: a few seconds after going to standby, it leaves the network.
- **On**: Wake-on-LAN, repeated every 2 seconds until the TV says it is on.
- **Off**: the power key (`KEY_POWER`) over the remote control websocket on port 8002. That key toggles, so it only goes out over a connection that is already open, right after the TV said it is on. Connecting can take long, so the connection stays open while the TV is on. Off waits 2 seconds first: a receiver that goes off may already take the TV along over HDMI-CEC.
- Both show at once and are carried out in the background. If the TV does not follow (60 seconds for on, 45 for off), the switch shows what the TV says again. A new command replaces the one under way, so the last command always wins.
- Switched on with its own remote, the TV shows as on once its API says so: about 30 seconds.

Nothing else: no volume, sources or apps.

## The Frame: a media player

Recognised when you add it. It only shows what the TV itself says:

| State | The TV |
|---|---|
| `on` | shows something; `source` is the input, or empty for an app or a menu of the TV |
| `idle` | shows art (`source` is *Art*, *Kunst* in Dutch) |
| `off` | sleeps |
| unknown | was showing something and stopped answering, or does not say what it shows |

- **On** selects the first HDMI input, **off** goes to art, and **select source** goes to an input or to art. A sleeping TV is woken first: with Wake-on-LAN, and over IP Control while it is in standby but still on the network (it ignores Wake-on-LAN then).
- A command is done when the TV confirms it. Until then it is repeated; after 20 seconds (90 when it has to wake) it fails with an error. A new command replaces the one under way.
- **Volume**: set, step and mute, read every 5 seconds while it is on.

It uses three channels of the TV itself: the quick settings (inputs) and the art channel, both websockets on port 8002, and IP Control (volume, and on from standby) on port 1516. The websockets only let clients in from the subnet of the TV. Leaving art always goes by selecting an input: the "off" of the art channel ends on a settings page. Tried on a 2024 model (LS03D); other years may differ. If the state is not what the TV shows, download the diagnostics of the entry: they hold the last answer of every channel.

<!-- ha-marketplace:exclude-start -->
## Installation

In Home Assistant: *Settings > Marketplace*, add `https://github.com/bramnauta/samsung-tv-power-ha` as a custom repository and install *Samsung TV Local*. Or copy `custom_components/samsung_tv_power` to `custom_components` in your configuration folder and restart.

[![Start setting up Samsung TV Local in your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=samsung_tv_power)
<!-- ha-marketplace:exclude-end -->

## Setup

1. Switch the TV on.
2. *Settings > Devices & services > Add integration > Samsung TV Local*.
3. Fill in the IP address and a name. The MAC address for Wake-on-LAN is optional: left empty it uses the MAC address the TV reports (its API calls it `wifiMac`, but on a wired TV it can be the wired one). If the TV does not wake, fill in the MAC of the connection it uses.
4. Press *Submit* on the next step; the TV asks on screen whether *Home Assistant TV Power* may connect. Choose *Allow*.

The entity is a switch, `switch.<name>`, or for The Frame `media_player.<name>`.

For The Frame, first switch on *IP Remote* on the TV (*Settings > All Settings > Connection > Network > Expert Settings*), and let it show a normal picture, no art, when you press *Submit*.

For Wake-on-LAN, the TV needs *Power on with mobile* / network standby enabled.
