# Ruff 0.17.6 upgrade

[Issue #996](https://github.com/hexafe/metroliza/issues/996) isolates the upgrade
from the grouped dependency proposals. Keep the exact 59 stable lint rules
enabled by Ruff 0.15.10, as enumerated in [`pyproject.toml`](../../pyproject.toml).
Keep lint preview disabled and retain the prior unused-variable naming
convention. Intentional unused names can consist entirely of underscores or
be underscore-prefixed ASCII names ending in a letter or digit. Ruff 0.17.6 otherwise exempts additional Unicode names from
`F841`. The existing per-file exceptions, Python 3.11 target and file
inclusion/exclusion remain in effect. The new default rules need separate review
before adoption. There is no new lint findings baseline, and the independent
`C901` complexity ratchet remains at its reviewed cap of 147.

The CLI and static CI job both use `requirements-dev.txt`. The
`ruff-check` pre-commit hook uses the matching `v0.17.6` tag.
The Dependabot config on `dev` excludes Ruff from `python-dependencies`.
Once that config is synchronized to the default branch `main`, GitHub will
propose Ruff version updates individually against `dev`. A Ruff update must
synchronize the pre-commit version before integration.
[Branch policy](../release_checks/branching_strategy.md#03-current-dependabot-policy)
[GitHub's grouping rules](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference#groups)

## Comparison on the same tree

These Linux/Python 3.11 measurements use the unmodified configuration and
source at dev commit `19bdf30d324fd7efa60194a906c279b536100f53`
(tree `66192a16624f8c7e91928ec27ebb9e2cd306848a`).
The 0.17.6 failure matches the total reported by the
[#1294 static job](https://github.com/hexafe/metroliza/actions/runs/46342298008/job/141596595683)
on grouped head `f03188f3ac621090b144727e8952de8f0e2855b1`.
The older 0.16.4 totals of 1,678 on its then-base and 1,671 on #973 are
historical observations on different trees, preserved in [Issue #996](https://github.com/hexafe/metroliza/issues/996).
[#1194](https://github.com/hexafe/metroliza/pull/1194) was an intermediate
grouped proposal for Ruff 0.17.3.

| Ruff with the original config | Enabled rules | Added vs. 0.15.10 | Dropped vs. 0.15.10 | Findings | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0.15.10 | 59 | 0 | 0 | 0 | 0 |
| 0.16.4 | 413 | 372 | 18 | 3,710 | 1 |
| 0.17.6 | 407 | 365 | 17 | 3,689 | 1 |

Ruff 0.16.4 added these exact default rules relative to 0.15.10.

```text
ASYNC100 ASYNC105 ASYNC115 ASYNC116 ASYNC210 ASYNC220 ASYNC221 ASYNC222 ASYNC230 ASYNC251 B002
B003 B004 B005 B006 B008 B009 B010 B012 B013 B014 B015 B016 B017 B018 B019 B020 B021 B022 B023
B025 B026 B029 B030 B031 B032 B033 B035 B039 BLE001 C400 C401 C402 C403 C404 C405 C406 C408 C409
C410 C411 C413 C414 C415 C417 C418 C419 D419 DTZ001 DTZ002 DTZ003 DTZ004 DTZ005 DTZ006 DTZ007
DTZ011 DTZ012 DTZ901 EXE001 EXE002 EXE004 EXE005 FA100 FA102 FLY002 FURB105 FURB122 FURB129
FURB132 FURB136 FURB157 FURB161 FURB162 FURB163 FURB166 FURB167 FURB168 FURB169 FURB177 FURB181
FURB188 FURB192 G010 G101 G201 G202 I001 INT001 INT002 INT003 ISC004 LOG001 LOG002 LOG009 LOG014
LOG015 N999 PERF101 PERF102 PERF402 PGH005 PIE790 PIE794 PIE796 PIE800 PIE804 PIE807 PIE808
PIE810 PLC0105 PLC0131 PLC0132 PLC0205 PLC0206 PLC0208 PLC0414 PLC3002 PLE0100 PLE0101 PLE0115
PLE0116 PLE0117 PLE0118 PLE0303 PLE0304 PLE0305 PLE0307 PLE0308 PLE0309 PLE0604 PLE0605 PLE0643
PLE0704 PLE1132 PLE1142 PLE1205 PLE1206 PLE1300 PLE1307 PLE1310 PLE1507 PLE1519 PLE1520 PLE1700
PLE2502 PLE2510 PLE2512 PLE2513 PLE2514 PLE2515 PLR0124 PLR0133 PLR0206 PLR0402 PLR1704 PLR1708
PLR1711 PLR1716 PLR1722 PLR1730 PLR1733 PLR1736 PLR2044 PLW0120 PLW0127 PLW0128 PLW0129 PLW0131
PLW0133 PLW0177 PLW0211 PLW0245 PLW0406 PLW0602 PLW0604 PLW0642 PLW0711 PLW1501 PLW1507 PLW1508
PLW1509 PLW1510 PLW2101 PT010 PT014 PT020 PT025 PT026 PT031 PTH124 PTH210 PYI001 PYI002 PYI003
PYI004 PYI005 PYI006 PYI007 PYI008 PYI009 PYI010 PYI012 PYI013 PYI015 PYI016 PYI017 PYI018
PYI019 PYI020 PYI025 PYI026 PYI029 PYI030 PYI032 PYI033 PYI034 PYI035 PYI036 PYI041 PYI042
PYI043 PYI044 PYI045 PYI046 PYI047 PYI048 PYI049 PYI050 PYI052 PYI055 PYI057 PYI058 PYI059
PYI061 PYI062 PYI063 PYI064 PYI066 RET501 RUF007 RUF008 RUF009 RUF010 RUF012 RUF013 RUF015
RUF016 RUF017 RUF018 RUF019 RUF020 RUF022 RUF023 RUF024 RUF026 RUF028 RUF030 RUF032 RUF033
RUF034 RUF040 RUF041 RUF046 RUF048 RUF049 RUF051 RUF053 RUF057 RUF058 RUF059 RUF063 RUF068
RUF100 RUF101 RUF200 S102 S110 S112 SIM101 SIM102 SIM103 SIM107 SIM113 SIM114 SIM115 SIM117
SIM118 SIM201 SIM202 SIM208 SIM210 SIM211 SIM220 SIM221 SIM222 SIM223 SIM401 SIM905 SIM911 T100
TC004 TC005 TC007 TC010 TRY002 TRY004 TRY201 TRY203 TRY401 UP001 UP003 UP004 UP005 UP006 UP007
UP008 UP009 UP010 UP011 UP012 UP014 UP017 UP018 UP019 UP020 UP021 UP022 UP023 UP024 UP025 UP026
UP028 UP029 UP030 UP031 UP032 UP033 UP034 UP035 UP036 UP037 UP039 UP040 UP041 UP043 UP044 UP045
UP046 UP047 UP049 UP050 W605 YTT101 YTT102 YTT103 YTT201 YTT202 YTT203 YTT204 YTT301 YTT302
YTT303
```

It dropped these default rules.

```text
E401 E402 E701 E702 E703 E711 E712 E713 E714 E721 E731 E741 E742 E743 F403 F405 F406 F722
```

Ruff 0.17.6 restored `F406` to the defaults and removed
`DTZ001 DTZ005 DTZ006 DTZ007 DTZ011 DTZ012 DTZ901` relative to 0.16.4.
[Ruff 0.16.0 default expansion](https://github.com/astral-sh/ruff/releases/tag/0.16.0)
[Ruff 0.17 default changes](https://github.com/astral-sh/ruff/pull/28786)

Ruff 0.17.6 with its defaults reported these counts by rule.

```text
B008=4 B009=14 B010=20 B017=2 B018=4 B023=116 B026=1 BLE001=739 C400=1 C401=5 C405=2 C408=251
C409=6 C414=3 EXE001=20 FLY002=11 FURB136=5 FURB157=6 FURB162=4 FURB167=10 FURB188=2 FURB192=6
I001=1215 ISC004=35 LOG001=3 LOG014=1 PIE790=1 PIE807=18 PIE810=8 PLC0206=1 PLC0208=2 PLC0414=26
PLE0304=1 PLE0307=1 PLE0309=2 PLE0605=1 PLR0124=21 PLR0402=31 PLR1704=3 PLR1711=15 PLW1510=49
PYI034=2 PYI036=3 PYI041=8 RET501=17 RUF007=11 RUF010=3 RUF012=52 RUF015=1 RUF022=16 RUF034=2
RUF046=138 RUF059=31 RUF100=132 S102=16 S110=62 S112=4 SIM102=46 SIM103=4 SIM114=7 SIM115=5
SIM117=106 SIM118=7 SIM905=1 TRY004=65 TRY401=1 UP006=1 UP012=15 UP017=36 UP022=1 UP031=1
UP033=1 UP034=10 UP035=97 UP037=121
```

To recover the full 0.16.4 inventory from that list, set `I001` to 1,218 and
`SIM102` to 44 and add `DTZ001=8 DTZ005=4 DTZ007=5 DTZ011=3`. Every reported
finding in either inventory came from a rule added since 0.15.10.

## Verification

Run the following baseline commands with each Ruff version in its own environment
from the comparison tree. `--show-settings` reports `linter.rules.enabled`.
The JSON result lets you compare counts by diagnostic code. Exit 1 records
diagnostics and exit 2 indicates a tool error.

```sh
python -m ruff --version
python -m ruff check --no-cache --show-settings pyproject.toml
python -m ruff check --no-cache --output-format json .
```

With the new config, 0.17.6 resolves the same 59 rules as 0.15.10 and the full
check exits 0. The existing `C901` command reported 146 findings with each
version. The focused policy test exercises a clean file and verifies that an
undefined name, late import and unused Unicode name each fail on the expected
rule. Future updates should repeat the rule/file inventory comparison and the
full check, run the matching hook and policy tests, and assess intentional rule
changes separately.

```sh
python -m ruff check .
pre-commit run ruff-check --all-files
python -m pytest -q tests/test_ruff_policy.py tests/test_complexity_ratchet.py \
    tests/test_requirements_hygiene.py tests/test_ci_policy_sync.py
```
