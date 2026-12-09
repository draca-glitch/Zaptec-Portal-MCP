# Changelog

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
