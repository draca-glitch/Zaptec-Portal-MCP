# Zaptec-Portal-MCP

An MCP server and a small Python client for a Zaptec EV charging installation: which chargers
there are, what each is doing now, who charged how much and when. It is written for the owner of
an installation, such as a housing association with chargers in its garage, who wants an AI
agent to answer questions about it and prepare the monthly settlement.

Unofficial: not made by, endorsed by or supported by Zaptec. It talks to the Zaptec cloud through
the API Zaptec publishes at <https://docs.zaptec.com> and nothing else. No call is taken from the
portal or the app.

**This version only reads.** It cannot pause or resume charging, restart a charger or change a
current limit. See [Not built](#not-built).

Python 3.9 or later, standard library only.

## Tools

| Tool | What it gives |
|---|---|
| `zaptec_installations` | The installations the login sees: name, address, time zone, chargers, current limits, whether charging needs authorization |
| `zaptec_installation` | One installation with its settings; with `users=true` the people who charged there in the last year |
| `zaptec_circuits` | The circuits of an installation with their fuse and the chargers on each |
| `zaptec_chargers` | The chargers: name, serial number, installation, circuit, type |
| `zaptec_status` | Every charger of an installation as it is now: charging, connected, disconnected, offline, with power and session energy |
| `zaptec_charger_state` | One charger now: mode, power, session energy, current and voltage per phase, warnings, firmware; `all=true` for every observation |
| `zaptec_sessions` | Finished sessions of an installation or a charger for a time range: charger, user, charge card, start, end, kWh |
| `zaptec_usage` | Zaptec's usage report for a time range: sessions and kWh per user, per charger or per charge card |
| `zaptec_firmware` | Firmware version per charger, how many run each version, and what Zaptec reports as not up to date |

All nine are marked read-only for the client that shows them.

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
zaptec firmware
zaptec forget                       # drop the kept login token
```

Answers are JSON. An error is one line on stderr and exit code 1; a mistyped command gets the
usage text and exit code 2.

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

- Installations where charging needs authorization: users and charge cards in sessions and in
  the usage report have only met the stand-in. So has a login that sees several installations.
- More than one page of anything: the installation has fewer chargers and fewer sessions a
  month than fit on a page.
- A 429. None came.
- Whether the usage report leaves out the end of the range as the archive does. Month by month
  the two agreed.

An answer the client cannot make sense of becomes an error that names the place in the code, not
the content: the content may be something that should not be shown.

## Not built

- Anything that changes the installation: pause, resume, restart, deauthorize, the available
  current, charger settings, session priority.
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
