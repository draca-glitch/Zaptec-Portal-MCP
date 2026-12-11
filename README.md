# Zaptec-Portal-MCP

An MCP server and a small Python client for a Zaptec EV charging installation: which chargers
there are, what each is doing now, who charged how much and when. It is written for the owner of
an installation, such as a housing association with chargers in its garage, who wants an AI
agent to answer questions about it and prepare the monthly settlement.

Unofficial: not made by, endorsed by or supported by Zaptec. It talks to the Zaptec cloud through
the API Zaptec publishes at <https://docs.zaptec.com> and nothing else. No call is taken from the
portal or the app.

**It reads, and it can make nine changes:** restart a charger, pause a charge, resume a paused
charge, stop and deauthorize a charge, have a charger upgrade its firmware, give a session a
priority, set limits of one charger, and set the available current and two settings of an
installation. All nine are switched off until you switch them on, and each is shown before it is
sent: see [Restarting a charger](#restarting-a-charger),
[Pausing, resuming and the available current](#pausing-resuming-and-the-available-current) and
[The other changes](#the-other-changes).
What it does not do is under [Not built](#not-built).

Python 3.9 or later, standard library only.

## Tools

| Tool | What it gives |
|---|---|
| `zaptec_installations` | The installations the login sees: name, address, time zone, chargers, current limits, whether charging needs authorization |
| `zaptec_installation` | One installation with its settings; with `users=true` the people who charged there in the last year |
| `zaptec_circuits` | The circuits of an installation with their fuse and the chargers on each |
| `zaptec_chargers` | The chargers: name, serial number, installation, circuit, type |
| `zaptec_status` | Every charger of an installation as it is now: charging, connected, disconnected, offline, with power and session energy |
| `zaptec_charger_state` | One charger now: mode, power, session energy, current and voltage per phase, warnings, firmware and since when it runs that version; `all=true` for every observation |
| `zaptec_sessions` | Finished sessions of an installation or a charger for a time range: charger, user, charge card, start, end, kWh |
| `zaptec_usage` | Zaptec's usage report for a time range: sessions and kWh per user, per charger or per charge card |
| `zaptec_firmware` | Firmware version per charger, how many run each version, and what Zaptec reports as not up to date; `history=true` adds since when each charger runs its version |
| `zaptec_restart_charger` | Restarts one charger. Without `confirm_token` it only shows what would be sent |
| `zaptec_pause_charging` | Pauses the charge at one charger that is charging. Without `confirm_token` it only shows what would be sent |
| `zaptec_resume_charging` | Lets a paused charge go on. Without `confirm_token` it only shows what would be sent |
| `zaptec_set_available_current` | Sets the amperes the chargers of an installation may draw together. Without `confirm_token` it only shows what would be sent |
| `zaptec_stop_and_deauthorize` | Ends the charge at one charger and takes its authorization away. Without `confirm_token` it only shows what would be sent |
| `zaptec_upgrade_firmware` | Tells one charger no car is connected to to upgrade its firmware. Without `confirm_token` it only shows what would be sent |
| `zaptec_prioritize_session` | Gives the session at one charger current before the others. Without `confirm_token` it only shows what would be sent |
| `zaptec_set_charger_limits` | Sets limits of one charger: maximum and minimum current, phases, offline values, meter interval. Without `confirm_token` it only shows what would be sent |
| `zaptec_set_installation_settings` | Sets the three-to-one phase switch current and the minimum power when offline. Without `confirm_token` it only shows what would be sent |
| `zaptec_write_log` | What was sent from here to change the site, and how each went |

The nine tools that change things are marked for the client as such, the other ten as read-only.
A call with an argument the tool does not have is an error and runs nothing, so a misspelt
`confirm_token` is not taken for a call without one.

## Install

```
git clone https://github.com/draca-glitch/Zaptec-Portal-MCP
cd Zaptec-Portal-MCP
pip install .            # gives the commands zaptec and zaptec-mcp
```

Without installing, `python3 -m zaptec_portal` is the command line and
`python3 -m zaptec_portal.server` the MCP server, run from the clone.

## The login

```
mkdir -p ~/.config/zaptec-portal
cp secrets.env.example ~/.config/zaptec-portal/secrets.env
chmod 600 ~/.config/zaptec-portal/secrets.env        # then put the login in it
```

Zaptec's documentation says API access belongs to a login with the **owner** or **service** role on
the installation, and recommends one made for the purpose (a service account) instead of a
person's own. Zaptec support sets that up. What a login without those roles gets is up to Zaptec;
the client passes on their refusal as it comes.

Other settings are optional: see `settings.env.example`.

## Register the server

Claude Code:

```
claude mcp add zaptec -- zaptec-mcp
```

Any other MCP client: a stdio server whose command is `zaptec-mcp`.

## Command line

```
zaptec installations
zaptec status                       # every charger now; name the installation if the login sees several
zaptec state P01 --all
zaptec sessions --month 2026-11
zaptec sessions --since 2026-11-10 --until 2026-11-13 --charger P01
zaptec usage --month 2026-11 --by user
zaptec firmware --history           # with since when each charger runs its version
zaptec restart P01                  # shows what a restart would do, sends nothing
zaptec restart P01 --send           # shows it, asks for a typed yes, then sends
zaptec pause P01                    # the same two steps for a pause, and for: zaptec resume P01
zaptec current 32                   # what setting the available current to 32 A would do; --send to send
zaptec upgrade P02                  # the same two steps for a firmware upgrade, and for: zaptec deauthorize P01
zaptec priority P01 10 --phases 3   # at least 10 A on three phases for the session at P01
zaptec limits P01 --max-current 10 --offline-phases auto
zaptec settings --phase-switch-current 8 --minimum-power-when-offline on
zaptec log                          # what was sent from here
zaptec forget                       # drop the kept login token
```

Answers are JSON. An error is one line on stderr and exit code 1; a mistyped command gets the
usage text and exit code 2. A change that was sent and whose
outcome is unknown ends with exit code 3, a fault in the program itself with 4, an interrupt
(Ctrl-C) with 130. An interrupt while the answer to a change is awaited is the unknown outcome,
exit code 3, and one during the watch or the read-back after it still gives the result, exit
code 0. Where there is no stdout, or its reader has gone, what was read is dropped. Only the
result of a change that was sent goes to stderr then. The question before a change, like an
error, shows names with letters such as å, ä, ö where the terminal can show them, and escapes
them where it cannot.

## Time ranges

- A range is a month (`2026-11`) or `since` and `until`. `until` is not included.
- A day means midnight local time of the installation. A time without an offset is local; with
  an offset or `Z` it is the moment it says.
- A session belongs to the range it **ended** in. That is how Zaptec's archive selects them, so a
  session that ran over midnight on the last day of a month is in the next month.
- A session that is still running is not in the archive. `zaptec_charger_state` shows it.
- A session Zaptec has voided, usually because a corrected one replaced it, is counted under
  `voided` and never in the totals.
- Where charging needs no authorization, a session has no user and no charge card. Ask for the
  usage per charger then (`--by charger`): per user it is one group without a name.

## Restarting a charger

A restart does what the restart button in Zaptec's portal does. A charge that is running on that
charger is interrupted.

It is switched off. Put the line `ZAPTEC_WRITES=1` in `~/.config/zaptec-portal/settings.env` to
switch it on. The line counts only in one of the two settings files, and only in a plain file
on a disk that nobody but its owner can write (`chmod go-w`). Both files are read, and one yes
is enough only while nothing in either of them says otherwise. Anything else about the switch
is a no: another value, another spelling, a second line that is not the same yes, a yes in a
file that may not hold it, a file that cannot be read or is no text, and something in the
place of a file that is no plain file. Who may write a file is asked of the file the line was
read from. A comment line says nothing. In the environment of the process the
variable does nothing. The files are read again at every preview and every send, the last time
after the line in the log is written and before the request is made, so taking the line out
also stops a server that is already running. A program that uses the library and builds its
settings itself (`Config(writes=True)`) instead of reading the files has switched it on itself.

This is how one restart goes:

1. **A preview.** `zaptec restart P01`, or the tool without `confirm_token`, sends nothing. The
   charger has to be named in full, by name, serial number or id. Zaptec is asked whether that
   charger still carries the name and serial number the kept list has for it: the list is kept
   for an hour (`ZAPTEC_LIST_CACHE`), and a name may have moved to another charger since. Then
   its state is read anew. The preview shows what it is doing: online or offline, a car charging
   or connected, or that Zaptec does not say. It also shows the last restart from here in the
   last 24 hours that left or may have left, with how it went. A try that was refused or never
   left is not mentioned.
2. **A yes from a person.** On the command line `--send` shows the preview and asks, and sends
   after `yes` typed at a terminal. Through MCP the preview comes with a `confirm_token` that is
   good once, for five minutes, for that charger. The agent is told to show the preview and to
   call again with the token only after the person said yes. A newer preview replaces the token
   of an older one.
3. **One more look.** Before the send, Zaptec is asked again. If the charger no longer carries
   the name and serial number of the preview, nothing is sent. Nothing is sent either if it went
   online or offline since, or if its mode changed (no car, a car connected, charging). Those
   two are all that is compared: one car that left and another that came are not noticed. A
   preview is good for one send, for ten minutes on the machine's steady clock and on its wall
   clock (a clock that was set back ends it too), asked when the send is called for and once
   more after this look. It is good only as it was given: it is compared as it is written out,
   and the program acts on its own copy of it. No login is made between this look and the send.
   If the login token runs out in between, nothing is sent and a new preview is needed.
4. **A line in the log** `~/.local/state/zaptec-portal/writes.jsonl` says the restart is about to
   be sent. If that line cannot be written, nothing is sent. The log must be a plain file under
   its own name; a symbolic link in its place is refused.
5. **The command is sent once.** It is not repeated after a gateway error, after a 429 or after
   a token the service turns down.
6. **The answer is logged**: `accepted`, `refused`, `unknown` or `not_sent`. Accepted is a status
   that says yes together with an answer whose end arrived and that the program knows as a yes.
   The end has arrived when the empty line after the headers came and with it the whole length
   Zaptec gave, or the line that closes an answer sent in chunks. A yes is then nothing at all,
   or only spaces and line ends; an empty JSON object; or a JSON object that holds a `Code` from
   200 to 299, as a whole number, and nothing else but `Details` or `Message` in words. What
   those words say is not read. Refused means Zaptec or the charger turned it down and nothing
   was done; Zaptec's code 528 at the top of an answer counts as that also when the status says
   200. Unknown is everything else: no answer came, its end did not arrive or was not marked, it
   holds more than the program knows of a yes, or it is a fault at Zaptec's end. The charger
   may have restarted. Do not send it again; read the charger's state. Not sent
   means the request could not leave this machine, or the switch was taken out at the last
   moment. If the outcome cannot be written to the log, the error or the result says so; the log
   then still says `sending` for that try.
7. **The charger is watched** after an accepted restart, every 15 seconds for up to
   `ZAPTEC_VERIFY` seconds (150 unless set: a Zaptec Pro took about two minutes to report its new
   start. A client that gives a tool less time than that needs a smaller `wait`).
   A look does not wait for a busy service and makes no login, and none is begun more than a
   second after the wait is over; one that has begun can take as long as one request
   (`ZAPTEC_TIMEOUT`). `seen: true` means that after the send the charger reported an uptime
   lower than the one it had reported before. `seen: false` is no proof that it did not
   restart. A charger that had reported no uptime before is not watched: there is nothing to
   compare with. A look that is not answered is skipped, and none is made once the login token
   has less than five minutes left. If no look was answered, the result says that the charger
   could not be read, and the log gets no `not_seen`. Interrupting the watch with Ctrl-C still
   gives the result of the send.

`zaptec log` and `zaptec_write_log` show what was sent and how it went. A line that says
`sending` with nothing after it is a restart whose outcome nobody knows. The next preview for
that charger says so for 24 hours, also after later tries that were refused, until a later
restart of that charger was accepted, and as long as the line is among the newest 256 KiB of
the log.

What these guards are not:

- They stop mistakes. Someone who can run programs as the same user can write the settings
  file, or point `ZAPTEC_SETTINGS`, `ZAPTEC_SECRETS` or `HOME` at a file of their own.
- Through MCP the server cannot tell who said yes. The person's yes is asked for by the agent,
  and by the MCP client where it asks before a tool that is marked as changing things. Keep
  `zaptec_restart_charger` out of every list of tools that run without a question.
- Two programs restarting the same charger at the same moment are not kept apart.
- A refusal is looked for in the status and at the top of the answer. A code that Zaptec wraps
  deeper inside an answer is not found.
- The moment a new start is compared with is taken on this machine's clock before the request
  is made. The pause that keeps requests apart and the connecting come after it, so it is early
  by as long as those take. The charger's reports carry Zaptec's time: on a machine whose clock
  is slow, a start from shortly before the send can be taken for one after it.
- An interrupt (Ctrl-C) between the line in the log and the send leaves the log at `sending`
  and says nothing more. The next preview calls that try unknown. One that lands while the
  outcome is written down is said with the outcome.
- The answer is read as HTTP frames it. What a service sends after the end it announced is not
  seen, and a `Code` of 200 next to words that say no is a yes. Any other status from 400 to
  499 than 408 is taken as a refusal.
- The preview shows the name a charger has in Zaptec. Whether that is the parking spot you mean
  is for you to know.

## Pausing, resuming and the available current

These three are made as the restart is: the same switch (`ZAPTEC_WRITES=1` in a settings file),
a preview that sends nothing, a yes to that preview (typed at a terminal, or a one-time
`confirm_token` through MCP), a line in the log before the send, one send that is never
repeated, and the same three outcomes: accepted, refused, unknown. A preview is good once, for
ten minutes, and only for the change it was made for.

**Pause** (`zaptec pause`, `zaptec_pause_charging`) is Zaptec's command 506. The car stays
connected and does not charge again until the charge is resumed, from here or from Zaptec's
portal or app. Zaptec takes a pause only from a charger that is charging, so any other charger
gets an error instead of a preview, and a charger that stopped charging between the preview and
the yes needs a new preview. Afterwards the charger is watched as after a restart, and seen
means it reported the stop: a final stop that is set, and a mode that says it does not charge
(a mode that cannot be read is no sign). Where Zaptec lists the mode or the final stop more
than once without a time and the values differ, which one is the newest is not known: the
state counts as not known, and neither a pause nor a resume gets a preview.

**Resume** (`zaptec resume`, `zaptec_resume_charging`) is Zaptec's command 507. Zaptec takes it
only from a charger whose charge was paused, which shows as connected, finished, with a final
stop set. A car that is full shows as connected, finished without that stop, and a car that
waits for authorization or a schedule is not started by a resume: both get an error instead of
a preview. Seen means the final stop is no longer set.

**The available current** (`zaptec current AMPS`, `zaptec_set_available_current`) is what the
chargers of an installation may draw together. One value is set for all phases, from 0 to the
maximum current of the installation as Zaptec gives it; a value per phase is not offered.
Zaptec balances the installation anew at once, so every car that is charging there gets more or
less within seconds, and below 6 A none charges. The preview reads the installation anew and
shows what is set now; if that changed before the yes, a new preview is needed. Afterwards the
installation is read once more, and seen says whether it shows the new value.

- Zaptec asks for at most one change of the available current in 15 minutes. A second one from
  here within that time is refused. Every change that left this machine counts: accepted,
  unknown, and refused too, since a service that answers no may still have taken it; only one
  that never left (`not_sent`) does not. A change made by this program itself is counted by the
  machine's steady clock, so setting the wall clock forward does not free it, nor does a log
  that was deleted. Changes of other programs on the machine are counted by the times in the
  log of changes: a time ahead of the clock counts as just now, and a line that may be such a
  change but cannot be read as one (cut off, without a time, changed by hand) counts as made
  when the log was last written. A log that cannot be read, or that grew past what is read of
  it within that time or with no time in what is read, refuses too. Ids are compared without
  regard to the case of their letters.
- Two programs that use the same log cannot both send within the 15 minutes, also when they
  reach the log under different names (a link to its folder, a hard link): the log file itself
  is locked while it is read and the `sending` line is written, with `flock` on Linux, macOS and
  the BSDs and with `msvcrt.locking` on Windows (written for Windows, not run there). Where the
  system offers neither, no available current is changed, and the error says why. The log must
  be a plain file under its own name: a log path that is a symbolic link is refused. A lock that
  is held is not waited for: that change is not sent, with a message saying another one is being
  sent; any other failure of the lock says which error it was. Version 0.3.0 kept its lock in
  a separate `writes.jsonl.lock`, which is no longer used and may be deleted.
- A refused change of the available current says that Zaptec refused it and what the
  installation shows after the refusal, read anew. A 429 on it is Zaptec's own limit, with the
  wait Zaptec named. Changes made by other programs elsewhere or in the portal are not in the log.
- What the rule does not catch: another program on the same machine after the wall clock was set
  forward by 15 minutes or more (only this program's own changes are counted on the steady
  clock), and an installation whose limits change between the last read before the send and the
  send itself.
- Where a load balancer or an energy system steers the installation through Zaptec, it sets
  its own value again, sooner or later. Nothing here sees that system. A yes after which the
  old value still stands is reported as accepted and not seen, with a note.
- The maximum current of the installation is not changed from here.

## The other changes

Five more, added in 0.4.0. Each is made as the ones above: off unless `ZAPTEC_WRITES=1` stands in
a settings file, a preview first, a plan that is good once for ten minutes, the charger or the
installation read again before the send, a line in the log before the request, one request, and
an answer that is not a clear yes reported as an unknown outcome. None of the five has been sent
to a real charger: what Zaptec answers to them is known from its description only.

- **Stop and deauthorize** (`zaptec_stop_and_deauthorize`, Zaptec's command 10001) ends a charge
  and takes its authorization away. Only a charger with a car connected gets a preview. Other
  clients of Zaptec report that this command is answered with a fault and carried out all the
  same: here that is an unknown outcome, and the state of the charger says what happened. Where
  charging needs no authorization, what the charger does next is not documented; a pause is the
  known way to stop a charge there.
- **Firmware upgrade** (`zaptec_upgrade_firmware`, command 200). Zaptec decides which version a
  charger gets and whether it gets one. The charger restarts in it, so only a charger no car is
  connected to gets a preview. The watch looks for another version; an upgrade usually takes
  longer than the watch. Whether an owner login may send it is not known.
- **Session priority** (`zaptec_prioritize_session`) gives the session that runs at a charger at
  least so many amperes (6 to 32) on one or three phases, before the sessions without a priority.
  The others share what is left and may get none, and Zaptec does not check that the installation
  has that much to give. It is sent for the session the preview showed: another session at the
  charger by then needs a new preview. Nothing is read back: the allocated current in the state
  of the charger is the sign. How a priority is taken back is not documented.
- **Limits of a charger** (`zaptec_set_charger_limits`): maximum and minimum current (0 to 32 A),
  the most phases (1 or 3), the offline current (0 to 32 A, or -1 for Zaptec's own choice), the
  offline phases (`auto`, `1`, `2`, `3`, `all`) and the seconds between meter values. Zaptec says
  the maximum and the minimum current should generally not be set, since they override its load
  balancing; the preview says so. The three currents are read back from what the charger reports;
  the others cannot be.
- **Settings of an installation** (`zaptec_set_installation_settings`): the current below which a
  three-phase charge is moved to one phase, and whether a charger that is offline gives only its
  minimum current. Read back from the installation. It goes through the same call as the
  available current and is not counted toward its 15 minutes.

Locking the cable is not among them: Zaptec's published API has no call for it.

## How it treats Zaptec's service

Zaptec publishes [usage guidelines](https://docs.zaptec.com/docs/api-usage-guidelines) and a
[fair use policy](https://docs.zaptec.com/docs/api-fair-use-policy). The client is built to them:

- Every request carries `User-Agent: Zaptec-Portal-MCP/<version>`.
- The login token is kept until shortly before it runs out. One login a day is normal.
- The lists of installations and chargers, the circuits and the firmware list are fetched once
  an hour at most and kept on disk. A charger name that is not in the list makes the list be
  read again, but not more often than every 15 minutes.
- Requests are spaced so that they stay under ten a second.
- When the service answers 429 the client waits at least as long as it asks, longer each time,
  and gives up after four waits. If it asks for more than a minute the client does not wait at
  all: it says how long was asked for and leaves the retry to the caller.
- Only published calls are used.

Beyond what Zaptec asks for, by this client's own choice: the state of a charger is read once a
minute at most (asking again sooner gives the same answer, with the time it was read), a list
longer than 5 000 rows is refused, and one question about sessions makes 60 requests at most.

An agent that asks for the status of an installation every minute is polling, and Zaptec asks
integrations not to. For a live feed Zaptec offers message subscriptions, which need an
arrangement with Zaptec and are not built here.

## What is kept on disk

In `~/.cache/zaptec-portal`, readable by the owner only:

- `token.json`: the login token. For its lifetime, about a day, it is worth as much as the
  password. `zaptec forget` removes it.
- The kept lists and states, as the tools give them. That includes the names and e-mail
  addresses of the people who charged, if `zaptec_installation` was asked for them.

Never written there and never given by a tool: charger PIN codes, OCPP and webhook secrets and
connection details, routing ids, signed meter values and signed session records, the numbers of
charge cards, the internal and security logs of a charger, and its MAC addresses and SIM
identities. Of a charger's observations, those are left out by their number, and one the client
does not know by its name.

The files are private to their owner. The folder is too when the client creates it or when it
carries the client's own name; a folder with another name, set through `ZAPTEC_CACHE_DIR`, keeps
the access it has.

The log of changes, `~/.local/state/zaptec-portal/writes.jsonl`, is private to its owner too:
the program makes it so each time it writes. A line holds the time, the login it was sent with,
the charger's name, serial number and id, the installation's name, how it went, and up to 300
characters of what Zaptec answered. It is never shortened or removed by the program. The folder
is private when the program makes it; a folder that is already there keeps the access it has.

The password, and every login token until it has run out, are blanked in what Zaptec answered
and in error messages before those are cut, shown or logged. They are found character by
character in these spellings and in any mix of them: as they are, URL-encoded (UTF-8, Latin-1
or Windows-1252), as JSON escapes, and as HTML entities by name or by number, the Windows-1252
numbers that browsers accept included. An answer that is a page is shown without its tags, and
there they are found also where tags stood between their characters. They are not found in
another encoding (Base64, another character set, an accented letter written as a letter and a
separate accent), as a named entity that stands for two characters at once, behind more than
16 zeros in a numbered entity, or cut apart by tags in an answer that is quoted with its tags
(JSON). They are not looked for in results: a charger that carries the password as its name is
shown by its name.

The names, e-mail addresses and charging times of the people who use the chargers are personal
data. Whoever runs this for an installation is responsible for what happens to them.

## What is proven and what is not

The client was written from Zaptec's published description of the API and is tested against a
stand-in for the service (`tests/stub_api.py`) with a made-up site (`tests/site_data.py`).

On 2026-12-09 version 0.1.0 was run, reading only, against one real installation: twelve Zaptec
Pro chargers, charging without authorization, an ordinary portal login with the owner role.

- Every command of the command line and every tool of the server answered.
- The sessions of a month from the archive and Zaptec's usage report for the same month gave the
  same number of sessions and the same kWh for every charger, in each of three months.
- The login was made once; the runs after it used the kept token.

What the live service does differently from its description, and the client reads either way:

- Field names come in PascalCase and a field without a value is left out.
- The list of installations has no time zone and no number of chargers. The details have both.
- The state of a charger comes as numbered values without names. The names are Zaptec's own,
  from its table of constants (`zaptec_portal/observations.py`).
- Zaptec's firmware list called chargers on four different versions all up to date, with an
  available version older than any of them. The tool passes that on as reported and adds how
  many chargers run each version.

Not proven on a live service:

- **The restart, beyond one run.** One restart has been sent to a real charger (a Zaptec Pro,
  through the MCP server, 10 December 2026): the preview named it, Zaptec answered the command
  with a yes that held nothing, and the charger reported its new start 118 seconds after the
  send. That one run is where the 150 seconds of `ZAPTEC_VERIFY` come from; other charger
  models and slower connections have not been timed. A
  refused command (Zaptec's code 528, from its documentation), a lost answer and a yes that
  holds more than nothing have only met the stand-in. Should a yes be something other than
  nothing, an empty JSON object or a JSON object with only a `Code` from 200 to 299 and words,
  that restart is reported as unknown although it was done, with the answer in the message and
  the log (`answer`, the first 300 characters); that is the safe side. The preview
  asks Zaptec for the one charger (`GET /api/chargers/{id}`) and expects the name and serial
  number the list gives; the two agreed on that one charger.
- **Pause, resume and the available current.** None of the three has been sent to a real
  installation. That Zaptec refuses a pause from a charger that is not charging and a resume
  from one that is not paused, and that it takes `availableCurrent` up to the maximum current,
  comes from its documentation. What it answers to an accepted change of the available current
  is not known: should it be more than nothing, an empty JSON object or a JSON object with only
  a `Code` from 200 to 299 and words, the first real change is reported as unknown although it
  was done, as described for the restart. How soon a charger reports a final stop after a pause
  has not been timed.
- Installations where charging needs authorization: users and charge cards in sessions and in
  the usage report have only met the stand-in.
- **A login that sees several installations** has been read live (two installations, one of them
  a single home charger of another model): every call that is about one installation asks which
  one, and answers for the one that is named. No change has been sent with such a login.
- More than one page of anything: the installation has fewer chargers and fewer sessions a
  month than fit on a page.
- A 429. None came.
- Whether the usage report leaves out the end of the range as the archive does. Month by month
  the two agreed.

An answer the client cannot make sense of becomes an error that names the place in the code, not
the content: the content may be something that should not be shown.

## Not built

- What Zaptec's published API has no call for: starting a charge, locking the cable, users and
  charge cards, alerts, switching automatic firmware updates on.
- The available current per phase and the maximum current of an installation.
- Live updates through Zaptec's message subscriptions.
- The authorization modes of the Integrations API.
- The older charge-history call. Zaptec removes it on 1 January 2027; sessions come from the
  archived-sessions call from the start.

Zaptec has announced that the password login this client uses will be replaced by another OAuth
flow in 2027, without a date so far.

## Tests

```
python3 -W error -m unittest discover -s tests
```

Nothing in `tests/` comes from a real installation.

## License

MIT, see `LICENSE`.
