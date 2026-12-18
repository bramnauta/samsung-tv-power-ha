# Samsung TV Power

A minimal Home Assistant integration that does one thing: switch a Samsung TV (Tizen, 2016 and later) on and off, locally and without the Samsung cloud, with a state you can trust.

- **State**: every half second it reads `PowerState` from the TV's own API (`http://<tv>:8001/api/v2/`): `on` is on, `standby` is off. A TV that was on and stops answering stays on for 10 seconds and then becomes *unknown*, never *off* (that may be the network). A TV that was off and does not answer is off: a few seconds after going to standby, it leaves the network.
- **On**: the power key when the TV still answers with `standby` (just switched off), otherwise Wake-on-LAN. Never when the TV is on. A TV takes about 30 seconds after waking before its API says `on`, so after this command the switch is on at once; if the TV has not said `on` after 45 seconds, the switch shows what the TV says again.
- **Off**: the power key (`KEY_POWER`) over the remote control websocket on port 8002, only when the TV has just said it is on, and only once. The power key toggles; this way off never turns the TV on. Off during a pending on waits until the TV is on.
- A command waits for the previous one to finish, so the last command always wins.
- Switched on with its own remote, the TV shows as on once its API says so: about 30 seconds.

Nothing else: no volume, sources, apps or art mode.

<!-- ha-marketplace:exclude-start -->
## Installation

In Home Assistant: *Settings > Marketplace*, add `https://github.com/bramnauta/samsung-tv-power-ha` as a custom repository and install *Samsung TV Power*. Or copy `custom_components/samsung_tv_power` to `custom_components` in your configuration folder and restart.

[![Start setting up Samsung TV Power in your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=samsung_tv_power)
<!-- ha-marketplace:exclude-end -->

## Setup

1. Switch the TV on.
2. *Settings > Devices & services > Add integration > Samsung TV Power*.
3. Fill in the IP address and a name. The MAC address for Wake-on-LAN is optional: left empty it uses the MAC address the TV reports (its API calls it `wifiMac`, but on a wired TV it can be the wired one). If the TV does not wake, fill in the MAC of the connection it uses.
4. Press *Submit* on the next step; the TV asks on screen whether *Home Assistant TV Power* may connect. Choose *Allow*.

The entity is a switch, `switch.<name>`.

For Wake-on-LAN, the TV needs *Power on with mobile* / network standby enabled.
