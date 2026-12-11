# Changelog

## 0.4.0 (2026-12-11)

Five more changes to the site, the rest of what Zaptec's published API lets an owner change. Each
is made as the four before: off unless `ZAPTEC_WRITES=1`, a preview, a plan good once, a line in
the log before the one request, an unclear answer reported as unknown. None of the five has been
sent to a real charger.

- **`zaptec_stop_and_deauthorize`** (command 10001): ends a charge and its authorization. Only for
  a charger with a car connected. A fault as the answer is an unknown outcome, since other clients
  report that Zaptec answers this command with one and carries it out.
- **`zaptec_upgrade_firmware`** (command 200): only for a charger no car is connected to. The
  watch looks for another firmware version.
- **`zaptec_prioritize_session`**: at least 6 to 32 A on one or three phases for the session that
  runs at a charger. Sent for the session the preview showed. Nothing is read back.
- **`zaptec_set_charger_limits`**: maximum and minimum current, the most phases, offline current
  and phases, meter interval. The preview passes on Zaptec's own advice against setting the
  maximum and the minimum. The three currents are read back.
- **`zaptec_set_installation_settings`**: the three-to-one phase switch current and the minimum
  power when offline. Read back. Not counted toward the 15 minutes of the available current.
- Command line: `zaptec upgrade`, `deauthorize`, `priority`, `limits`, `settings`, each showing
  what would be sent unless `--send` is given.
- The log of changes has the events `upgrade`, `deauthorize`, `priority`, `limits` and `settings`,
  the last three with what was set.
- A note about an earlier try in a preview now names the change in full ("The pause of charging
  at this charger was sent from here at ...").

## 0.3.1 (2026-12-10)

The 15-minute rule for the available current, made to hold where it did not.

- **The lock is on the log of changes itself**, no longer on a file beside it named after it.
  Two programs that reach the same log under two names (a link to its folder, a hard link)
  could both send; now the log file is opened and locked while it is read for the last change
  and the `sending` line is written. `flock` on Linux, macOS and the BSDs, `msvcrt.locking` on
  Windows (not run there). Where the system has neither, no available current is changed and
  the error says why; before, the check then ran without a lock. The old `writes.jsonl.lock` is
  no longer used and may be deleted.
- **The log must be a plain file under its own name**: a symbolic link in its place is refused
  for every change, also one that points nowhere or to a device.
- **A lock that fails for another reason than being held says which error it was**, instead of
  "another change is being sent right now".
- **A refused change of the available current counts for the 15 minutes**, as an accepted and
  an unknown one do: a service that answers no may have taken it. Only one that never left
  (`not_sent`) does not count. The message no longer says "nothing was done": it says Zaptec
  refused it and what the installation shows, read anew after the refusal. A 429 on the change
  is called Zaptec's own limit, with the wait it names.
- **A change made by this program is counted on the steady clock**, so a wall clock set forward
  or a deleted log does not free the 15 minutes for it. In the log, a time ahead of the clock
  counts as just now, and a line that may be such a change but cannot be read as one (cut off,
  without a time, changed by hand) counts as made when the log was last written. A log that
  outgrew what is read of it with no time in that part refuses.
- **Ids of installations and chargers are read in lower case**, from the service and in the
  log, so the same id in capital letters is the same id.
- **Undated reports that disagree say nothing**: where Zaptec lists the mode or the final stop
  of a charger more than once without a time and with different values, the state is not known
  and neither a pause nor a resume gets a preview. A pause is seen only with a mode that says
  the charger does not charge; a mode that cannot be read is no sign.
- **The question before a change shows names with å, ä, ö** as the terminal can, for restart,
  pause, resume and current, as error lines already did.
- The README now says that exit code 3 and the result on stderr hold for all four changes.

## 0.3.0 (2026-12-10)

Three more changes to the site, each made as the restart is: off unless `ZAPTEC_WRITES=1`
stands in a settings file, a preview first, a yes to that preview, a line in the log before the
send, one send, and accepted, refused or unknown as the outcome.

- **Pause a charge** (`zaptec pause <charger>`, `zaptec_pause_charging`): Zaptec's command 506.
  Only a charger that is charging gets a preview, since Zaptec refuses a pause in any other
  state. Afterwards the charger is watched for the stop, a final stop that is set.
- **Resume a paused charge** (`zaptec resume <charger>`, `zaptec_resume_charging`): Zaptec's
  command 507. Only a charger that shows as connected, finished, with a final stop set gets a
  preview.
- **Set the available current of an installation** (`zaptec current <amps> [installation]`,
  `zaptec_set_available_current`): one value for all phases, from 0 to the maximum current of
  the installation. The installation is read anew for the preview and again before the send,
  and once more afterwards to see whether it shows the new value. A second change within 15
  minutes of one sent from here is refused, as Zaptec asks.
- **A tool call with an argument the tool does not have is an error** and runs nothing; the
  tool schemas say so (`additionalProperties: false`). Before, a misspelt `confirm_token` was
  ignored and the call was taken for a new preview.
- A preview and a `confirm_token` are good only for the change they were made for: the token of
  a restart does not send a pause.
- In the log of changes the event is `restart`, `pause`, `resume` or `current`; a change of the
  available current carries `installation_id` and `amps`.
- **An error on the command line shows names as the terminal can**: a name with å, ä or ö was
  written as `\xe4`. A login that sees several installations has now been read live.
- **Checked by an independent party before release**, which found and this version closes: a
  number of amperes that only claims to be a number, the newest of two reports of the same
  observation not being the one acted on, digits of other scripts read as a mode, a pause or
  resume "seen" with a time from before the send, the 15 minutes passing when two programs sent
  at once, when the log had grown past what is read of it or could not be read, an installation
  renamed at Zaptec since the list was kept, the number of a refused charger command read as a
  refusal of an update, and a question that rounded the amperes it asked about.
- **Not run live**: none of the three has been sent to a real installation. See the README.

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
