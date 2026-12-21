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
| Models | Home Assistant's LiteLLM integration talks to Luna's gateway at `http://192.168.88.241:4000` with its own key |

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

## Day to day

```bash
virsh -c qemu:///system list --all          # state (the server's user is in the libvirt group)
virsh -c qemu:///system domifaddr haos --source arp
virsh -c qemu:///system shutdown haos       # clean stop; `start` to start
```

Home Assistant updates the OS and itself from its own settings page. Backups: Settings → System → Backups.
