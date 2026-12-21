# Home Assistant on Luna's server

Luna Assistant uses Home Assistant for the smart home: devices, automations, the remote's screens and voice.
It runs as **Home Assistant OS in a KVM virtual machine** on the same server as Luna (owner's decision,
2026-12-21). This is the installation the Home Assistant project recommends: the machine updates itself,
keeps its own backups, and the whole machine can later move to a small box of its own.

## Layout

| Part | Where |
|---|---|
| Virtual machine | `haos`: 2 vCPU, 4 GB RAM, 32 GB disk at `/var/lib/libvirt/images/haos.qcow2`, starts with the server |
| Network | Bridge `br0` over `enp3s0`; the server keeps its MAC and `192.168.88.241`, the machine gets its own LAN address |
| Image | Home Assistant OS 18.4 (`haos_ova-18.4.qcow2.xz`, sha256 checked against the GitHub release digest) |
| Address | `192.168.88.93`, a static lease on the router pinned by HomeSec; HomeSec lists it as «Home Assistant» (infrastructure) |
| Web address | Port 80: `http://192.168.88.93/` at home, `http://100.65.202.127/` inside the tailnet (Tailscale on the server forwards port 80 to the machine). Port 8123 answered only until the first setup was finished |
| Models | LiteLLM integration → Luna's gateway `http://192.168.88.241:4000`, key alias `home-assistant` ($10 per 30 days). Conversation agent «luna-fast» with Luna's prompt, device control limited to exposed entities; the preferred Assist pipeline «Луна» (Russian) uses it, simple commands are handled locally first |
| Backups | Daily at 04:45 to the machine's own disk, 7 copies, encrypted; the owner keeps the key (emergency kit). A copy off the machine is still to be set up |
| Luna's token | A long-lived token «Luna» from the owner's profile, in LunaGPT `.env` as `HA_TOKEN` |
| MQTT | Add-on «Mosquitto broker», port 1883 only (1884, 8883, 8884 closed), starts with the machine, watchdog on. HomeSec logs in as `homesec`, a login of the add-on only (not a Home Assistant account); its password lives only in the Pi's HomeSec `.env` (`HS_MQTT_*`) |
| HomeSec | Read-only, published by HomeSec over MQTT discovery: `sensor.homesec_person_<id>_internet` per child and `sensor.homesec_unowned_devices`; unavailable when HomeSec stops |
| TV in the hall | Sony KD-55A8 through Android TV Remote: `media_player.televizor_v_zale` (exposed to Luna) and `remote.televizor_v_zale`. It changes volume only in steps, so Luna gets the script `script.televizor_v_zale_gromkost` (louder, quieter, mute; 1–15 steps). The same TV through Google Cast is `media_player.televizor_v_zale_translyatsiya`, hidden from Luna. Power state checked 2026-12-21: off stays off, `turn_on` wakes it in a second |
| Wall panel | User `pult` (not an admin) and the «Пульт» dashboard on the Talisman phone; described in the Talisman repository, `docs/panel.md` |

## Install

The script needs root: it installs KVM and libvirt and changes the server's network. Run it inside tmux:

```bash
tmux new -s haos
sudo bash ~/projects/LunaGPT/deploy/home-assistant/install-vm.sh
```

The network change protects itself: a timer restores the old settings 4 minutes after `netplan apply`
unless the bridge has come up with `192.168.88.241` and reaches the router. The backup of `/etc/netplan`
is kept in `/root/netplan-backup-<time>`.

After the script, HomeSec reports the machine as a new device: mark it «Инфраструктура».

## Known gaps

- Text to speech through the gateway does not work yet: the LiteLLM integration asks for mp3, and Gemini
  TTS returns only PCM or WAV. Voice is a later step; it needs a format the integration accepts.
- The gateway has no speech-to-text model yet.
- The REST call `/api/conversation/process` uses the built-in agent unless `agent_id` is given: Luna passes
  `conversation.luna_fast`.

## Day to day

```bash
virsh -r -c qemu:///system list --all       # state; read-only works without the libvirt group
virsh -c qemu:///system shutdown haos       # clean stop; `start` to start
```

Tailscale forwarding, if it is ever lost: `tailscale serve --bg --tcp 80 tcp://192.168.88.93:80`.

Home Assistant updates the OS and itself from its own settings page. Backups: Settings → System → Backups.
