# Changelog

## 0.2.1 (2026-12-10)

- **A restarted charger is watched for 150 seconds by default** (`ZAPTEC_VERIFY`, was 45). The
  one real restart showed its new start 118 seconds after the send, so 45 seconds always ended
  with "not seen". An MCP client that gives a tool less than that still gets the accepted
  restart; pass a smaller `wait` there, or 0, and read the charger's state afterwards.

## 0.2.0 (2026-12-10)

The first change to the site: a charger can be restarted. Everything else still only reads.

- **Restart a charger** (`zaptec restart <charger>`, `zaptec_restart_charger`): Zaptec's command
  102, the same as the restart button in its portal. Switched off unless `ZAPTEC_WRITES=1` stands
  in one of the two settings files, in a plain file on a disk that only its owner can write;
  the variable does nothing in the environment, and the files are read again at every preview,
  at every send and once more after the line in the log is written. One yes is enough only
  while nothing in either file says otherwise: another value or spelling, a yes in a file that
  may not hold it, or a file that cannot be read switches it off.
- **A preview first**, which sends nothing. It asks Zaptec whether the charger still carries the
  name and serial number the kept list has for it, and reads its state anew. Then a yes: typed
  at a terminal for the command line, a one-time `confirm_token` (five minutes, bound to the
  charger, replaced by a newer preview) through MCP. Before the send both are asked again, and a
  charger that was renamed, went online or offline, or changed its mode since the preview needs
  a new one. A preview is good for one send, for ten minutes (asked when the send is called for
  and again after the last look), and only as it was given. No login is made between the last
  look and the send.
- **Written down before it is sent**: a line in `~/.local/state/zaptec-portal/writes.jsonl` says
  `sending` before the command leaves, and without that line nothing is sent. Afterwards
  `accepted`, `refused`, `unknown` or `not_sent`, then `seen` or `not_seen` where the charger
  was watched and could be read. `zaptec log` and
  `zaptec_write_log` read it. The password and the login tokens are blanked in the log and in
  error messages, in the spellings a service gives a text back in (as it is, URL-encoded, JSON
  escapes, HTML entities, and mixes of those; the README lists what is not found).
- **Sent once**: the command does not go through the path that repeats a read after a gateway
  error, a 429 or a turned-down token. Accepted is a status that says yes with an answer whose
  end arrived and that the program knows as a yes: nothing; an empty JSON object; or a JSON
  object with a `Code` that says yes and nothing else but words. An answer that does not arrive,
  whose end does not arrive or is not marked, that holds more than that or is a fault at
  Zaptec's end is reported as unknown, with
  the instruction not to send again; on the command line that is exit code 3. The next preview
  for that charger mentions it for 24 hours, or until a later restart of it was accepted.
- **Watched afterwards**: after an accepted restart the charger is read every 15 seconds for up
  to `ZAPTEC_VERIFY` seconds (default 45). It counts as seen when the charger reports, after the
  send, an uptime lower than the one it had reported before. Not seeing that is not a failure.
  Ctrl-C during the watch still gives the result (exit code 0). On the command line an
  interrupt while the answer to the restart is awaited is the unknown outcome (exit code 3), and
  one before the send is exit code 130.
- **Answers**: one larger than 8 MB is not read (it was 32), and one that breaks off before the
  length the service announced is an error instead of being read as if it were whole.
- **A change takes the charger's name in full.** A part of a name is still enough to read with.
- **Firmware since when**: the state of a charger now says since when it has reported the
  firmware version it runs (`firmware_since`), and `zaptec firmware --history` /
  `zaptec_firmware history=true` gives that for the chargers of an installation, the first 60
  of them, with one read per charger.
- **Tests run on GitHub** at every push (Python 3.9, 3.11 and 3.14).
- **Run live once**: one restart of a real Zaptec Pro through the MCP server was accepted and
  the new start was seen 118 seconds after the send, so the default 45 seconds do not see a
  Pro come back. Refusals and lost answers have only met the stand-in. See the README.

## 0.1.0 (2026-12-09)

First version. It only reads.

- **Client and command line** (`zaptec`): installations, one installation with its settings and
  the people who charged there, circuits, chargers, the live state of one charger, the live
  status of every charger of an installation, finished sessions for a time range, Zaptec's usage
  report per user, charger or charge card, and the firmware list.
- **MCP server** (`zaptec-mcp`): the same as nine tools, all marked read-only.
- **Sessions come from the archived-sessions call** (`GET /api/sessions/archived`). The older
  charge-history call is not used anywhere: Zaptec removes it on 1 January 2027.
- **Built to Zaptec's usage guidelines and fair use policy**: a User-Agent that names the
  program, the token kept until it runs out, lists fetched once an hour at most and kept on
  disk, a pause between requests, waiting when the service answers 429. By its own choice the
  client also reads the state of a charger once a minute at most and bounds how many requests
  one question can make.
- **Not passed on and not kept on disk**: charger PIN codes, OCPP and webhook secrets and
  connection details, routing ids, signed meter values and signed session records, the numbers
  of charge cards, a charger's internal and security logs, its MAC addresses and SIM identities.
- **Answers are not trusted to be well formed**: rows without a usable id are left out, numbers
  and times out of any sane range are dropped, a session that comes twice is counted once, a
  cursor that repeats ends the reading, and whatever else goes wrong is an error and no crash.
- **Observations have names**: the live service sends the state of a charger as numbered values
  without names, so the client carries Zaptec's own table (`zaptec_portal/observations.py`, from
  `GET /api/constants`), per kind of device.
- **Tested against a stand-in** for the API written from Zaptec's published description, with a
  made-up site, and then run, reading only, against one live installation of twelve Zaptec Pro
  chargers. What that proved and what it did not is in the README.
