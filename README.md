# Samsung TV Power

A minimal Home Assistant integration that does one thing: switch a Samsung TV (Tizen, 2016 and later) on and off, locally and without the Samsung cloud, with a state you can trust.

- **State**: every second it reads `PowerState` from the TV's own API (`http://<tv>:8001/api/v2/`): `on` is on, `standby` is off. A TV that was on and stops answering stays on for 10 seconds and then becomes *unknown*, never *off* (that may be the network). A TV that was in standby and stops answering is *off*.
- **On**: Wake-on-LAN, only when the TV is not on.
- **Off**: the power key (`KEY_POWER`) over the remote control websocket on port 8002, only when the TV has just said it is on, and only once. The power key toggles; this way off never turns the TV on.
- A command waits for the previous one to finish (up to 20 seconds), so the last command always wins.

Nothing else: no volume, sources, apps or art mode.

<!-- ha-marketplace:exclude-start -->
## Installation

In Home Assistant: *Settings > Marketplace*, add `https://github.com/bramnauta/samsung-tv-power-ha` as a custom repository and install *Samsung TV Power*. Or copy `custom_components/samsung_tv_power` to `custom_components` in your configuration folder and restart.

[![Start setting up Samsung TV Power in your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=samsung_tv_power)
<!-- ha-marketplace:exclude-end -->

## Setup

1. Switch the TV on.
2. *Settings > Devices & services > Add integration > Samsung TV Power*.
3. Fill in the IP address and a name. The MAC address for Wake-on-LAN is optional: left empty it uses the Wi-Fi MAC the TV reports. If the TV is wired and does not wake, fill in the MAC of its wired connection.
4. Press *Submit* on the next step; the TV asks on screen whether *Home Assistant TV Power* may connect. Choose *Allow*.

The entity is `media_player.<name>_aan_uit` (on/off), with only *turn on* and *turn off*.

For Wake-on-LAN, the TV needs *Power on with mobile* / network standby enabled.
