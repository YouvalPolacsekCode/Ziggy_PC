"""External assistant authorization at the shared action execution boundary."""
from core.agent import directory as device_directory
from core.agent import tools
from services.permissions.runtime import get_service
from services.permissions.shadow import command_to_capability


def unavailable():
    return {"ok": False, "message": "Unknown or unavailable device", "no_such_device": True}


def capabilities(dev):
    domain = dev["domain"]
    if dev.get("ir"):
        cap = {"ac": "climate.mode", "fan": "climate.mode", "tv": "media.playback",
               "projector": "media.playback", "soundbar": "media.playback"}.get(domain, "ir.power")
        return dict.fromkeys(("on", "off", "power"), cap)
    caps = {verb: command_to_capability(domain, service)
            for verb, (_, service) in tools._ONOFF_SERVICE.get(domain, {}).items()}
    if domain == "light":
        caps.update(on="light.onoff", off="light.onoff", set_brightness="light.brightness",
                    set_color="light.color")
    elif domain == "climate":
        caps.update(on="climate.mode", off="climate.mode", set_temperature="climate.setpoint")
    return caps


def decision(actor, device, cap, *, record):
    return get_service().authorize(
        subject=actor, action=cap, resource="device:" + device["entity_id"],
        context={"session": {"channel": "mcp"}, "context": {"actor_kind": "agent"}},
        record=record)


def readable(actor, device, cap):
    verdict = decision(actor, device, cap, record=False)
    return verdict.allowed and all(o.kind.value == "log_verbose" for o in verdict.obligations)


def visible(actor, dev):
    return any(readable(actor, dev, cap) for cap in set(capabilities(dev).values()))


def check_write(actor, dev, cap, confirmed):
    verdict = decision(actor, dev, cap, record=True)
    if not verdict.allowed:
        return unavailable()
    obligations = {o.kind.value for o in verdict.obligations}
    if obligations - {"log_verbose", "confirm"}:
        return {"ok": False, "message": "Complete this action in Ziggy to satisfy home policy."}
    if (dev["domain"] == "lock" or "confirm" in obligations) and not confirmed:
        return {"ok": True, "needs_approval": True, "device": dev,
                "message": "Ask the user to confirm this device action.",
                "data": {"kind": "needs_approval", "acted": False}}
    return None


async def legacy_ir(name, args, directory, actor):
    from core.handlers.ir_handler import _normalize_action
    from services import ir_manager
    from services.room_alias_bank import resolve_room

    domain = {"ir_set_ac_temperature": "ac", "ir_send_channel": "tv"}.get(name, args.get("device_type"))
    room = args.get("room")
    room = resolve_room(room.strip().lower()) if isinstance(room, str) and room.strip() else None
    candidates = [dev for dev in directory["devices"] if dev.get("ir") and dev["domain"] == domain
                  and (not room or dev["room"] == room)]
    if len(candidates) != 1:
        return unavailable()
    dev = candidates[0]
    remote = dev["ir_id"]
    cap = capabilities(dev)["power"]
    confirmed = args.get("confirmed") is True
    if name == "ir_set_ac_temperature":
        # The sender can power up the AC and change its mode before setting temperature.
        for required in ("climate.mode", "climate.setpoint"):
            refusal = check_write(actor, dev, required, confirmed)
            if refusal:
                return refusal
        temp = int(args["temperature"])
        mode = args.get("mode")
        if mode not in (None, "cool", "heat", "fan", "auto", "dry"):
            return unavailable()
        return await ir_manager.send_ac_temperature(remote, temp, mode=mode)
    if name == "ir_send_channel":
        refusal = check_write(actor, dev, "media.playback", confirmed)
        if refusal:
            return refusal
        channel = int(str(args["channel"]))
        if not 0 <= channel <= 9999:
            return {"ok": False, "message": "Channel must be between 0 and 9999."}
        return await ir_manager.send_channel(remote, channel)
    raw = args.get("action")
    if not isinstance(raw, str):
        return unavailable()
    command = _normalize_action(raw, domain)
    if domain in {"tv", "soundbar", "projector"} and command in {"mute", "volume_up", "volume_down"}:
        cap = "media.volume"
    elif command != "power":
        # Arbitrary learned buttons can trigger actions of unknown authority.
        return {"ok": False, "message": "This remote command requires the Ziggy app."}
    refusal = check_write(actor, dev, cap, confirmed)
    if refusal:
        return refusal
    if raw in {"on", "off"} and dev.get("state") == raw:
        return {"ok": True, "message": f"Already {raw}", "already": True}
    return ir_manager.send_ir_command(remote, command)


async def run_scoped(action, args, directory, actor, lang):
    name = action.name
    async def run(directory, arguments=args):
        return await action.run(arguments, directory=directory, actor=actor, lang=lang)

    if name in {"add_task", "list_tasks", "what_can_ziggy_do", "web_search"}:
        return await run(directory)
    if not actor or not actor.startswith("person:"):
        return unavailable()
    if name in {"ir_send_command", "ir_set_ac_temperature", "ir_send_channel"}:
        return await legacy_ir(name, args, directory, actor)
    if name in {"get_temperature", "room_occupancy"}:
        key = "sensors" if name == "get_temperature" else "presence"
        sensors = [s for s in directory.get(key, []) if readable(actor, s, "sensor.read")]
        scoped = {key: sensors}
        if name == "get_temperature":
            # The legacy fallback reads the unscoped home device map.
            return tools._exec_get_temperature(args, scoped, lang) or unavailable()
        return await run(scoped)
    if name == "query_devices":
        devices = [dev for dev in directory["devices"] if visible(actor, dev)]
        return await run({"devices": devices, "include_entity_ids": True})
    if name == "open_screen" and str(args.get("screen")).strip().lower() != "device":
        return await run({})
    if name not in {"open_screen", "show_device", "diagnose_device", "control_device",
                    "refresh_device", "release_light_hold"}:
        return {"ok": False, "message": "This tool requires the Ziggy app because its device scope cannot be verified."}
    eid = args.get("id" if name == "open_screen" else "entity_id")
    dev = device_directory.get_device(directory, eid) if isinstance(eid, str) else None
    if not dev:
        return unavailable()
    scoped = {"devices": [dev]}
    if name in {"show_device", "open_screen", "diagnose_device"}:
        return await run(scoped) if visible(actor, dev) else unavailable()
    confirmed = args.get("confirmed") is True
    if name in {"refresh_device", "release_light_hold"}:
        if name == "release_light_hold" and dev["domain"] != "light":
            return unavailable()
        cap = "system.refresh_device" if name == "refresh_device" else "light.onoff"
        refusal = check_write(actor, dev, cap, confirmed)
        return refusal or await run(scoped)
    if not isinstance(args.get("action"), str):
        return unavailable()
    verb = tools._norm_action(args["action"])
    cap = capabilities(dev).get(verb)
    if not cap:
        return unavailable()
    refusal = check_write(actor, dev, cap, confirmed)
    if refusal:
        return refusal
    if dev["domain"] in {"lock", "cover"} and not dev.get("ir"):
        verb = tools._ONOFF_SERVICE[dev["domain"]][verb][1].removesuffix("_cover")
    return await run(scoped, {**args, "action": verb, "confirmed": confirmed})
