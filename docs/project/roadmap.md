# Metroliza Roadmap

- Status: Active planning source of truth
- Owner: Product/architecture maintainer
- Last reviewed: 2026-11-30
- Next review: 2026-12-30 or the next release-cycle review, whichever comes first
- Planning unit: GitHub Issue
- Product backlog epic: [#925](https://github.com/hexafe/metroliza/issues/925)
- Feature catalog: [feature_catalog.md](./feature_catalog.md)

This is the current planning overview. The linked open GitHub Issues own executable scope,
dependencies and acceptance. The [documentation index](../README.md#roadmap-inventory) inventories
the dated plans and decisions retained for reference. Use the [release status](../release_checks/release_status.md)
for release evidence and the [manual hub](../user_manual/README.md) for user-facing instructions.
The consolidation itself is tracked in [#902](https://github.com/hexafe/metroliza/issues/902).

## 1. Planning principles

1. Establish the trustworthy product head before promoting or layering broad new scope.
2. Capture current behavior with sanitized fixtures before changing architecture.
3. Protect data integrity, reproducibility, diagnostics and rollback before visual polish.
4. Deliver one coherent vertical slice at a time; do not create new multi-month feature branches.
5. Keep behavior changes separate from structural extraction.
6. Share domain/application contracts across PyQt, CLI and automation.
7. Preserve local-first operation, SQLite ownership, offline dashboards, explicit fallbacks and
   compatibility until an approved product decision changes them.
8. Promote package/native paths only after numerical, end-to-end performance, packaging and
   maintenance evidence.
9. A roadmap bullet without an open Issue is an idea, not scheduled work.
10. Completed plans become release evidence, reference records or archive material rather than
    parallel active roadmaps.

## 2. Current repository and product state

Current topology decision: 2026-11-13 under
[#960](https://github.com/hexafe/metroliza/issues/960), as defined by the accepted
[branching strategy](../release_checks/branching_strategy.md).

- `dev` is the canonical branch for normal Issue-driven development and integration.
- `rc` supports freeze integration and historical redirects. Immutable `vX.Y.Z-rc.N` tags identify
  candidates. Receipts for the original `release/2026.09-rc1` cut under #1153 retain their names and SHAs.
- `main` is the GitHub default and production/history anchor. The name changes do not promote
  development or candidate product code or satisfy the release-owner decision.
- Historical June RC2 source is recoverable through `archive/2026.06-rc2/final`, not an accepted
  release. The historical `rc2` name was renamed to `rc` for hosted-blob compatibility; preserve
  the redirect and immutable recovery controls in #960.
- Canonical release metadata lives in `src/metroliza/app/version.py`. Branch topology does not
  assign a new build identity or replace exact packaged/manual evidence required for distribution
  and promotion under the [current release status](../release_checks/release_status.md),
  [release candidate checklist](../release_checks/release_candidate_checklist.md) and release-owner decision.

The 2026-11-30 inventory checked `dev` at `b0b064d9` with source version `0.8.0-dev.10`,
`rc` at `aedfb6e3` with source metadata `2026.09rc1(261031)`, and the historical RC2 recovery tag
`archive/2026.06-rc2/final` at `1eeeab27` with metadata `2026.06rc2(260711)`. June audit findings
and fixes are recorded in the [260609 module audit](../release_checks/full_module_audit_2026-06-08.md)
and the [260711 pass-two release check](../release_checks/rc2_audit_pass2_release_check_2026-07-11.md).
These are source observations. Packaging, delivery and acceptance are recorded per artifact in
the release-check documents.

The original 2026-10-27 source cut under #1153, the
[2026-08-22 branch-transition decision](../release_checks/rc2_branch_transition_decision_2026-08-22.md)
and [release status](../release_checks/release_status.md) retain their historical evidence and
separate qualification and release gates. The [Product Owner's #901 closure decision](https://github.com/hexafe/metroliza/issues/901#issuecomment-6640162330)
ended the June RC2 cycle without a release. Each future candidate follows the
[release candidate checklist](../release_checks/release_candidate_checklist.md), with exact-build
evidence and dispositions linked from [release status](../release_checks/release_status.md).

## 2.1. Version targets and the 1.0 boundary

The [accepted versioning policy](versioning_policy.md) under #1228/#920 starts with
`0.8.0-dev.1`: development packages advance `dev.N`, frozen candidates advance `rc.N`, and
`0.8.0` represents the accepted declared current scope. Bug fixes/features use patch/minor targets;
actual dates and artifact evidence remain separate. Historical calendar build receipts are unchanged.

`1.0.0` requires both a complete external-LLM parser authoring package and fully unified, complete
reports. Relevant parser handoff/interface/lifecycle/import/DB clauses remain with #950/#951/#928/
#927/#930; report/result/workbook/dashboard/preset clauses remain with #917/#936/#937/#935, consuming
#954/#945 where applicable. This records the PO target without requiring optional in-app provider/API
work or completion of all eight phases/entire epics. The detailed evidence contract stays in the
policy; capability maturity and existing prerequisites are not changed by a version assignment.

## 3. Roadmap overview

The phase tables cover the selected planning outcomes whose Issues were open on the review date.
See the [open Issue list](https://github.com/hexafe/metroliza/issues?q=is%3Aissue+is%3Aopen) for the
full backlog. Closed Issue records preserve delivered scope and dispositions. Sequences and exit
gates explain how the work builds on those foundations.

| Phase | Outcome | Principal open Issues |
|---|---|---|
| **0. Project control and branch truth** | One source of truth, full Issue backlog, explicit branch/release decision | [#921](https://github.com/hexafe/metroliza/issues/921), [#923](https://github.com/hexafe/metroliza/issues/923), [#925](https://github.com/hexafe/metroliza/issues/925) |
| **1. Reproducible baseline and toolchain** | Clean setup, canonical end-to-end fixture, bug sweep, trustworthy CI/diagnostics/performance evidence | [#906](https://github.com/hexafe/metroliza/issues/906), [#912](https://github.com/hexafe/metroliza/issues/912), [#913](https://github.com/hexafe/metroliza/issues/913), [#914](https://github.com/hexafe/metroliza/issues/914), [#918](https://github.com/hexafe/metroliza/issues/918), [#920](https://github.com/hexafe/metroliza/issues/920), [#922](https://github.com/hexafe/metroliza/issues/922), [#974](https://github.com/hexafe/metroliza/issues/974) |
| **2. Stable data and application core** | Versioned model, headless vertical slice, controlled import/OCR/database/filter/group/curation | [#915](https://github.com/hexafe/metroliza/issues/915), [#916](https://github.com/hexafe/metroliza/issues/916), [#926](https://github.com/hexafe/metroliza/issues/926), [#932](https://github.com/hexafe/metroliza/issues/932), [#945](https://github.com/hexafe/metroliza/issues/945) |
| **3. Stable analysis and reporting** | One result model, supported statistics/capability, presets, Excel, dashboard, optional Google | [#903](https://github.com/hexafe/metroliza/issues/903), [#904](https://github.com/hexafe/metroliza/issues/904), [#907](https://github.com/hexafe/metroliza/issues/907), [#933](https://github.com/hexafe/metroliza/issues/933), [#934](https://github.com/hexafe/metroliza/issues/934), [#935](https://github.com/hexafe/metroliza/issues/935), [#938](https://github.com/hexafe/metroliza/issues/938) |
| **4. Tabular, industrial and realtime product lines** | Shared contracts for large flat files, cache-first production data and replayable monitoring | [#939](https://github.com/hexafe/metroliza/issues/939), [#940](https://github.com/hexafe/metroliza/issues/940), [#941](https://github.com/hexafe/metroliza/issues/941) |
| **5. Reproducibility, automation and sharing** | Workspaces, CLI, scheduled jobs, history, accessibility hardening, baselines, visual recipes and evidence bundles | [#926](https://github.com/hexafe/metroliza/issues/926), [#942](https://github.com/hexafe/metroliza/issues/942), [#943](https://github.com/hexafe/metroliza/issues/943), [#945](https://github.com/hexafe/metroliza/issues/945), [#946](https://github.com/hexafe/metroliza/issues/946), [#947](https://github.com/hexafe/metroliza/issues/947), [#948](https://github.com/hexafe/metroliza/issues/948), [#949](https://github.com/hexafe/metroliza/issues/949), [#953](https://github.com/hexafe/metroliza/issues/953) |
| **6. Controlled extensibility and optimization** | Canonical imports, reviewed security, extension contracts, LLM parser assistance, measured native promotion | [#905](https://github.com/hexafe/metroliza/issues/905), [#906](https://github.com/hexafe/metroliza/issues/906), [#908](https://github.com/hexafe/metroliza/issues/908), [#951](https://github.com/hexafe/metroliza/issues/951) |
| **7. Stable release and lifecycle closeout** | Supported platform/build, manual evidence, accessibility/help, legacy/licensing decisions, 1.0 gate | [#920](https://github.com/hexafe/metroliza/issues/920), [#938](https://github.com/hexafe/metroliza/issues/938), [#946](https://github.com/hexafe/metroliza/issues/946), [#955](https://github.com/hexafe/metroliza/issues/955), [#956](https://github.com/hexafe/metroliza/issues/956), [#957](https://github.com/hexafe/metroliza/issues/957) |

Phases overlap where work is safely parallel, but their exit gates define dependency order. For
example, parser-profile documentation can progress while exact-head CI runs, but a new workspace
schema should not become stable before the canonical model and compatibility policy are accepted.

### Historyczny zapis audytu i priorytetów z 2026-11-22

Audyt dotyczy wersji lokalnej `feature/workflow-top10` (`fcff1b9c`). Odtworzenia wykonano
w Qt na Linuksie z danymi syntetycznymi. Zgłoszenia sprawdzono na GitHubie. Gałąź integracyjna
`dev` wskazywała `1b539c75`. Poniższe tabele i kolejność zachowują propozycję z dnia audytu.
Na 2026-11-30 wszystkie zgłoszenia z tabeli 20 poprawek były zamknięte jako zrealizowane.
W drugim zestawieniu na 2026-11-30 zamknięte były #930, #931, #954, #1088, #1239, #1089, #929, #928,
#936 i #937. Bieżący zakres i stan są w podlinkowanych zgłoszeniach oraz w tabelach faz.

#### Top 20 poprawek z audytu

Pozycje 1–10 pochodzą z poprzedniego audytu. Pozycje 11–20 rozszerzają jego zakres.
#1238 obejmuje dwa różne przypadki tej samej ścieżki receptur CSV.

| # | Oczekiwane zachowanie | Zgłoszenie |
|---:|---|---|
| 1 | Receptura CSV zachowuje wszystkie pliki i pokazuje ich liczbę przed startem. | Istniało przed rozszerzeniem [#1238](https://github.com/hexafe/metroliza/issues/1238) |
| 2 | Ponowny przegląd zachowuje ręczne poprawki niezmienionych raportów czekających na import. | Istniało przed rozszerzeniem [#1246](https://github.com/hexafe/metroliza/issues/1246) |
| 3 | Odświeżenie tego samego CSV zachowuje metryki i grupy. | Istniało przed rozszerzeniem [#1247](https://github.com/hexafe/metroliza/issues/1247) |
| 4 | Osobne wybory dla raportów zawierających NOK i tylko pomiarów NOK. | Istniało przed rozszerzeniem [#1248](https://github.com/hexafe/metroliza/issues/1248) |
| 5 | Receptura wymienia HTML i Excel przed startem oraz wskazuje konkretny plik do zastąpienia. | Istniało przed rozszerzeniem [#1236](https://github.com/hexafe/metroliza/issues/1236) |
| 6 | Powrót z HTML do Excela przywraca zapisaną w formularzu nazwę i wybór dodatkowego HTML. | Istniało przed rozszerzeniem [#1249](https://github.com/hexafe/metroliza/issues/1249) |
| 7 | Akcja „Pokaż pomiary” zawęża tabelę do wskazanego raportu. | Istniało przed rozszerzeniem [#1250](https://github.com/hexafe/metroliza/issues/1250) |
| 8 | Filtr ważności i przejście do starszych otwartych alarmów. | Istniało przed rozszerzeniem [#1245](https://github.com/hexafe/metroliza/issues/1245) |
| 9 | Wyszukiwanie zapisanych dopasowań według nazwy źródłowej, wspólnej lub referencji. | Istniało przed rozszerzeniem [#1244](https://github.com/hexafe/metroliza/issues/1244) |
| 10 | Konflikt zapisanej reguły zostawia otwarty formularz z wpisanymi danymi. | Istniało przed rozszerzeniem [#1251](https://github.com/hexafe/metroliza/issues/1251) |
| 11 | Industrial. Przywróć wyszukiwanie raportu po próbce, referencji i pliku. Po błędzie zablokuj zapis starego zaznaczenia. | Utworzone w rozszerzeniu [#1255](https://github.com/hexafe/metroliza/issues/1255) |
| 12 | Grupowanie. Szukaj po całym zakresie części, numerów próbek i nazw plików. Limit wyświetlania stosuj po wyszukaniu. | Utworzone w rozszerzeniu [#1256](https://github.com/hexafe/metroliza/issues/1256) |
| 13 | Biblioteka receptur. Zachowaj sprawne pozycje i wskaż wadliwy plik, gdy jednej receptury nie da się odczytać. | Utworzone w rozszerzeniu [#1253](https://github.com/hexafe/metroliza/issues/1253) |
| 14 | Daty w recepturach. Sprawdź obie daty i kolejność zakresu przy polu, przed uruchomieniem. | Utworzone w rozszerzeniu [#1252](https://github.com/hexafe/metroliza/issues/1252) |
| 15 | Wynik receptury CSV. Pokaż „Zakończono”, gdy oba pliki powstały. Przy wyniku częściowym podaj, czego zabrakło. | Istniało przed rozszerzeniem [#1238](https://github.com/hexafe/metroliza/issues/1238) |
| 16 | Zmiana ról kolumn CSV. Zachowaj zgodne grupy i limity. Przed zmianą wyjaśnij, które ustawienia trzeba poprawić. | Istniało przed rozszerzeniem [#1159](https://github.com/hexafe/metroliza/issues/1159) |
| 17 | Przegląd raportów. Gdy nic nie jest gotowe, pokaż różne następne kroki dla pustego źródła, błędu odczytu i kompletu duplikatów. | Utworzone w rozszerzeniu [#1257](https://github.com/hexafe/metroliza/issues/1257) |
| 18 | Wybór metryk CSV. Pokaż liczbę zaznaczonych poza wyszukiwaniem. Dodaj akcje zaznaczania i odznaczania widocznych. | Utworzone w rozszerzeniu [#1254](https://github.com/hexafe/metroliza/issues/1254) |
| 19 | Opcje wykresów. Wyjaśnij dozwolone wartości i wskaż błąd przy polu przed eksportem. | Utworzone w rozszerzeniu [#1258](https://github.com/hexafe/metroliza/issues/1258) |
| 20 | Edycja bazy. Pokaż przycisk zbiorczej zmiany nazw i liczbę zaznaczeń ukrytych przez filtr. | Utworzone w rozszerzeniu [#1259](https://github.com/hexafe/metroliza/issues/1259) |

#### 20 innych zgłoszeń rozważanych w audycie

Każdy wpis wskazuje pierwszy użyteczny zakres z istniejącego zgłoszenia. Pełne kryteria są w zgłoszeniu.

| # | Zgłoszenie | Pierwszy zakres do wdrożenia lub odbioru | Korzyść |
|---:|---|---|---|
| 1 | [#930](https://github.com/hexafe/metroliza/issues/930) | Odtwórz sprawdzoną kopię bazy do nowego pliku. | Użytkownik odzyskuje dane bez ruszania aktywnej bazy. |
| 2 | [#939](https://github.com/hexafe/metroliza/issues/939) | Wybór typu kolumny przed analizą, z podglądem konwersji. | Identyfikatory z zerem na początku zostają tekstem, błędne liczby są widoczne. |
| 3 | [#931](https://github.com/hexafe/metroliza/issues/931) | Zapisuj i wczytuj często używane zestawy filtrów. | Ustawienie tej samej zmiany albo referencji wymaga jednego wyboru. |
| 4 | [#932](https://github.com/hexafe/metroliza/issues/932) | Zapisuj reguły grupowania i sprawdzaj je na nowym pliku. | Ta sama reguła działa w następnym tygodniu bez ręcznego przypisywania wierszy. |
| 5 | [#935](https://github.com/hexafe/metroliza/issues/935) | Pokaż, co zmieni zapisany profil, przed jego zastosowaniem. | Łatwo ponowić eksport i zauważyć brakujące kolumny, filtry lub ustawienia. |
| 6 | [#954](https://github.com/hexafe/metroliza/issues/954) | Pokaż przed i po zapisaniu zmian w bazie oraz wskaż wyniki do odświeżenia. | Zmiana metadanych nie pozostawia starej analizy wyglądającej na aktualną. |
| 7 | [#1088](https://github.com/hexafe/metroliza/issues/1088) | Domknij czytelność Reports po zmianie motywu bez restartu. | Pola, zaznaczenia i statusy mają czytelny kontrast w jasnym i ciemnym trybie. |
| 8 | [#946](https://github.com/hexafe/metroliza/issues/946) | Przejdź import, grupowanie i eksport klawiaturą i czytnikiem ekranu. | Fokus, nazwę przycisku i zmianę statusu można rozpoznać w całej ścieżce. |
| 9 | [#955](https://github.com/hexafe/metroliza/issues/955) | Daj krótką pomoc przy decyzjach o OCR, parserze i pobraniu całego zbioru. | Wyjaśnienie jest dostępne tam, gdzie trzeba zdecydować. |
| 10 | [#1239](https://github.com/hexafe/metroliza/issues/1239) | Domknij odbiór receptur w gotowym programie na Windows. | Sprawdź oba szybkie starty z Home, własną recepturę i rzeczywiste wyniki. |
| 11 | [#1089](https://github.com/hexafe/metroliza/issues/1089) | Sprawdź cały ciąg import → grupowanie → gotowy raport dla zgłoszonego przypadku. | Same zapisane pomiary nie wystarczą. Odbiór obejmuje oczekiwane arkusze, wykresy i HTML. |
| 12 | [#929](https://github.com/hexafe/metroliza/issues/929) | Przy polu metadanych pokaż, skąd pochodzi sugestia OCR i co wymaga sprawdzenia. | Użytkownik szybciej rozstrzyga wątpliwe odczyty. |
| 13 | [#928](https://github.com/hexafe/metroliza/issues/928) | Sprawdź nowy profil parsera na próbce przed jego włączeniem i uprość powrót do poprzedniego. | Zmianę formatu raportu można obsłużyć bez ryzykowania dotychczasowego importu. |
| 14 | [#940](https://github.com/hexafe/metroliza/issues/940) | Pokaż źródło, zakres i aktualność danych z pamięci lokalnej przed analizą. | Użytkownik wie, na jakich danych liczy wynik, nawet gdy połączenie jest niedostępne. |
| 15 | [#941](https://github.com/hexafe/metroliza/issues/941) | Pokaż stan wznowienia monitora i punkt, od którego idzie dalej. | Po przerwaniu połączenia operator widzi, do którego momentu dane są kompletne. |
| 16 | [#936](https://github.com/hexafe/metroliza/issues/936) | Dodaj do Excela czytelne zestawienie źródła, zakresu, filtrów i grup. | Po przesłaniu pliku odbiorca rozumie, co zawiera i skąd wzięły się liczby. |
| 17 | [#937](https://github.com/hexafe/metroliza/issues/937) | Pokaż ostrzeżenia o danych i dostępny zakres na górze raportu HTML offline. | Odbiorca dostaje kontekst zanim otworzy pierwszy wykres. |
| 18 | [#949](https://github.com/hexafe/metroliza/issues/949) | Dodaj lokalną historię analiz z dostępem do wyników i użytych ustawień. | Wczorajszy wynik można odnaleźć bez szukania po folderach. |
| 19 | [#926](https://github.com/hexafe/metroliza/issues/926) | Zapisuj stan stanowiska roboczego i pozwól wskazać przeniesione źródło po otwarciu. | Praca między sesjami wraca do tego samego miejsca. |
| 20 | [#953](https://github.com/hexafe/metroliza/issues/953) | Przygotuj paczkę wyników Excel i HTML z kompletem zasobów do przekazania. | Wysyłka działa offline, z domyślnym wyborem samych wyników. |

#### Kolejność proponowana w dniu audytu

Poniższe zalecenia zachowują kolejność z dnia audytu. Dalsze prace mają zakres opisany w aktualnie
otwartych zgłoszeniach.

1. **Zabezpiecz poprawność wyników i danych.** Zacznij od [#1255](https://github.com/hexafe/metroliza/issues/1255), [#1238](https://github.com/hexafe/metroliza/issues/1238), [#1248](https://github.com/hexafe/metroliza/issues/1248) i [#1246](https://github.com/hexafe/metroliza/issues/1246).
   Następnie sprawdź domknięcie przypadku [#1089](https://github.com/hexafe/metroliza/issues/1089) od importu po wynik oraz odzyskanie bazy z [#930](https://github.com/hexafe/metroliza/issues/930).
2. **Skróć powtarzalną pracę.** Usuń utratę ustawień w CSV ([#1247](https://github.com/hexafe/metroliza/issues/1247), [#1159](https://github.com/hexafe/metroliza/issues/1159)) i recepturach ([#1252](https://github.com/hexafe/metroliza/issues/1252), [#1253](https://github.com/hexafe/metroliza/issues/1253)).
   Następnie przygotuj wąski pakiet [#931](https://github.com/hexafe/metroliza/issues/931), [#932](https://github.com/hexafe/metroliza/issues/932) i [#935](https://github.com/hexafe/metroliza/issues/935) z użyciem wspólnych reguł i profili.
3. **Domknij obsługę i odbiór.** Wykorzystaj pozostałe poprawki nawigacji, wyszukiwania i komunikatów. [#1239](https://github.com/hexafe/metroliza/issues/1239) oraz [#946](https://github.com/hexafe/metroliza/issues/946)
   obejmują odbiór na docelowym Windows. [#949](https://github.com/hexafe/metroliza/issues/949) i [#953](https://github.com/hexafe/metroliza/issues/953) korzystają z informacji o pochodzeniu wyników [#936](https://github.com/hexafe/metroliza/issues/936) i [#937](https://github.com/hexafe/metroliza/issues/937).

### Dependency and phase semantics

Under [#967](https://github.com/hexafe/metroliza/issues/967), an Issue's `## Dependencies` section
contains strict prerequisites only. `## Downstream consumers`, `## Cross-phase integration` and
conformance obligations keep important later relationships visible without reversing the strict
edge. A foundation may close with stable contracts, reference implementations/fixtures and one
accepted vertical slice; later adapters must pass those fixtures before their own Issues close.

Multi-phase Issues distinguish an early contract slice from later product integration or release
evidence. These slices keep the strict graph schedulable without pretending that the full feature
is complete early:

| Foundation | Earlier accepted slice | Later completion or integration |
|---|---|---|
| #917 result/provenance/error schema | baseline contracts begin in Phase 1 and support Phase 2 services | complete cross-renderer/report integration in Phase 3 |
| #920 compatibility/version/platform policy | version and compatibility rules begin in Phase 1 | packaged-platform and release-process closeout in Phase 7 |
| #944 diagnostics/redaction | #1011 safe-event/managed-log foundation and S1a startup/build events [#1039](https://github.com/hexafe/metroliza/issues/1039) | Supervised V1 [#1046](https://github.com/hexafe/metroliza/issues/1046) and the closed #944 diagnostic bundle record. Downstream Issues own their individual workflow evidence. |
| #952 performance envelopes | The [closeout](https://github.com/hexafe/metroliza/issues/952#issuecomment-7222194015) records the shared envelope, responsive report export, XLSX row limits, and CSV cancellation and cleanup, with Linux synthetic workload measurements. | [#939](https://github.com/hexafe/metroliza/issues/939), [#940](https://github.com/hexafe/metroliza/issues/940) and [#941](https://github.com/hexafe/metroliza/issues/941) own their workflow-specific size, load, freshness and recovery evidence as applicable. Open #903/#904 track further structural decomposition. |
| #946 accessibility | cross-product hardening required by #947 occurs in Phase 5 | complete manual release evidence in Phase 7 |

### #944 diagnostic delivery record

The [PO acceptance](https://github.com/hexafe/metroliza/issues/1037#issuecomment-5625839939) selected
supervised V1's direction. #1011 introduced the partial managed-log foundation, and
[#1046](https://github.com/hexafe/metroliza/issues/1046) implemented supervised V1.
[S1a #1039](https://github.com/hexafe/metroliza/issues/1039) adds safe correlated startup/provenance
events using current managed logs. V1 composes selected import/export adapters, a supervisor,
a bounded, crash-surviving local incident store, operator preview/export and migration away from
dual home/CWD logs for the supervised Windows onedir route.
The [#944 closeout](https://github.com/hexafe/metroliza/issues/944#issuecomment-7204118277) records
the integrated sanitized bundle and the frozen Windows EXE check for Help, preview and ZIP export,
including selected-incident export. Source CI and the scoped EXE check have their own receipts.
Candidate qualification and acceptance use the exact-build evidence in
[release status](../release_checks/release_status.md). Downstream Issues define any further workflow
payloads and evidence within their own scope. #917/#920 provenance and platform obligations still apply.

## 4. Phase 0 — Project control and branch truth

### Goal

Make GitHub the durable control plane and remove ambiguity about project state, branches and active
planning sources.

### Issues

| Issue | Outcome |
|---:|---|
| [#925](https://github.com/hexafe/metroliza/issues/925) | Complete product feature epic and Issue-linked backlog |
| [#921](https://github.com/hexafe/metroliza/issues/921) | Labels, milestones, repository defaults and branch protection |
| [#923](https://github.com/hexafe/metroliza/issues/923) | ChatGPT project sources/chats aligned to GitHub Issues and docs |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#899](https://github.com/hexafe/metroliza/issues/899) | Project specification, architecture, roadmap and issue-first workflow |
| [#911](https://github.com/hexafe/metroliza/issues/911) | Evidence-based inventory/disposition of every remote branch |
| [#924](https://github.com/hexafe/metroliza/issues/924) | Review/preserve/retire release branches without history loss |
| [#900](https://github.com/hexafe/metroliza/issues/900) | Completed canonical branch/release decision and non-destructive transition |

### Exit criteria

- full product and engineering backlog exists as Issues;
- every remote branch has a documented role/disposition;
- no active work depends only on a chat or stale roadmap checklist;
- the accepted candidate content and branch decision are recorded without force-push/history rewrite;
- `dev` is named as the canonical development base under the accepted #960 branching strategy;
- repository settings support issue/PR-driven work;
- `docs/project/` is the planning entry point and `docs/release_checks/` remains release evidence.

### Prohibited shortcuts

- merging historical branches wholesale;
- deleting branches before reviewing unique commits;
- renaming/promoting the default branch without terminal evidence;
- opening broad implementation PRs directly from an undocumented branch.

## 5. Phase 1 — Reproducible baseline and toolchain

### Goal

Create a clean, repeatable foundation that can prove whether future changes preserve product
behavior.

### Issues

| Issue | Outcome |
|---:|---|
| [#912](https://github.com/hexafe/metroliza/issues/912) | One sanitized end-to-end reference workflow from import to report |
| [#913](https://github.com/hexafe/metroliza/issues/913) | Canonical Python/Rust development and packaging environment |
| [#914](https://github.com/hexafe/metroliza/issues/914) | Pull-request quality gates and release smoke lanes |
| [#918](https://github.com/hexafe/metroliza/issues/918) | Representative benchmarks and Python/Rust parity foundation |
| [#922](https://github.com/hexafe/metroliza/issues/922) | Honest current-state code/data-flow and supported-workflow map |
| [#920](https://github.com/hexafe/metroliza/issues/920) | Initial compatibility, version identity and supported-platform policy |
| [#906](https://github.com/hexafe/metroliza/issues/906) | Eliminate or explicitly renew expiring reviewed security findings |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#917](https://github.com/hexafe/metroliza/issues/917) | Initial result/provenance/error contracts needed by cross-cutting foundations |
| [#944](https://github.com/hexafe/metroliza/issues/944) | Shared diagnostic envelope, bundle and redaction foundation with reference adapters |
| [#952](https://github.com/hexafe/metroliza/issues/952) | Initial workload classes, bounded-behavior and performance-envelope contracts |
| [#901](https://github.com/hexafe/metroliza/issues/901) | Historical exact-build Windows, Google, notices and legal gates. The June RC2 cycle closed without a release. |

### Repository-wide bug sweep

| Issue | Ordered quality outcome |
|---:|---|
| [#974](https://github.com/hexafe/metroliza/issues/974) | Complete-surface bug-sweep program and final acceptance |
| [#976](https://github.com/hexafe/metroliza/issues/976) | Build, CI, dependencies, packaging, and Windows audit |
| [#983](https://github.com/hexafe/metroliza/issues/983) | Security, confidentiality, configuration, diagnostics, and licensing audit |
| [#979](https://github.com/hexafe/metroliza/issues/979) | SQLite, cache, migration, persistence, and atomicity audit |
| [#980](https://github.com/hexafe/metroliza/issues/980) | Filtering, grouping, analytics, statistics, and Python/native parity audit |
| [#978](https://github.com/hexafe/metroliza/issues/978) | Import, parsing, OCR, archive, and validation audit |
| [#981](https://github.com/hexafe/metroliza/issues/981) | Reports, Excel, Google, dashboards, and atomic publication audit |
| [#977](https://github.com/hexafe/metroliza/issues/977) | Startup, PyQt lifecycle, threading, cancellation, and state audit |
| [#982](https://github.com/hexafe/metroliza/issues/982) | Tabular, industrial, realtime, and long-running workflow audit |
| [#984](https://github.com/hexafe/metroliza/issues/984) | Compatibility, import, dead-path, and packaged-discovery audit |
| [#985](https://github.com/hexafe/metroliza/issues/985) | Test-gap challenge and final residual-risk closeout |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#975](https://github.com/hexafe/metroliza/issues/975) | Exact baseline, one-primary-owner coverage ledger, finding protocol, and validator |

[#975](https://github.com/hexafe/metroliza/issues/975) established the baseline before the audit
waves. The initial Product Owner decision requires one audit PR at a time in table order. Any later
parallelization needs an explicit decision and proof that shared artifacts, test environments and
exact-baseline assumptions stay isolated. [#985](https://github.com/hexafe/metroliza/issues/985) runs
after every wave has a merged exact-SHA report or an explicit blocker. The audit control plane is
[docs/quality/bug_sweep/README.md](../quality/bug_sweep/README.md).

### Canonical baseline must exercise

1. source preflight and parser resolution;
2. native-text and/or OCR metadata path;
3. atomic SQLite persistence and duplicate behavior;
4. validation, missing/invalid/excluded values;
5. filtering and grouping;
6. descriptive, pairwise and capability analysis;
7. HTML dashboard and spreadsheet structure;
8. provenance, warnings and run identity;
9. actual timing/memory/backend environment.

### Exit criteria

- a fresh checkout follows one documented setup path;
- the canonical fixture contains no confidential data;
- expected parsed records, warnings, numerical results and report structures are versioned;
- local and CI commands are the same or explicitly shared;
- native extensions can be built/tested or fail with explicit supported fallback;
- diagnostics distinguish environment, parser, persistence, analysis and rendering failure;
- the shared #944 diagnostic/redaction contract is proven without requiring every downstream
  workflow payload;
- performance baselines identify fixture/environment/build and are not unsupported seed numbers;
- #917/#920 foundation slices and the initial #952 envelope are accepted for later consumers;
- every tracked path has exactly one primary #975–#985 audit owner, every confirmed finding has one
  authoritative Issue, and remaining uncertainty is categorized explicitly;
- exact packaged/manual release blockers are visible and owned.

## 6. Phase 2 — Stable data and application core

### Goal

Make the central import-to-analysis workflow versioned, headless and independent of widget state.

### Core architecture Issues

| Issue | Outcome |
|---:|---|
| [#915](https://github.com/hexafe/metroliza/issues/915) | Canonical source/report/measurement/validation/configuration/result model |
| [#916](https://github.com/hexafe/metroliza/issues/916) | First headless application-service vertical slice used by existing PyQt flow |

### Product Issues

| Issue | Outcome |
|---:|---|
| [#926](https://github.com/hexafe/metroliza/issues/926) | Workspace schema foundation, initially for the canonical slice |
| [#932](https://github.com/hexafe/metroliza/issues/932) | Canonical grouping, aliases, preview, presets and serialization foundation |
| [#945](https://github.com/hexafe/metroliza/issues/945) | Shell/context integration consuming #926 and #944 |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#927](https://github.com/hexafe/metroliza/issues/927) | Import orchestration, preflight, queue and parser/OCR ports |
| [#1015](https://github.com/hexafe/metroliza/issues/1015) | Persistent review/selection with the merged #1014/#1019/#1020 import contracts; reusable planner implemented in the Parsing host. Windows package acceptance remains separate. |
| [#1016](https://github.com/hexafe/metroliza/issues/1016) | Integrated persistent Reports owner in Home/Reports/Tools, with selected import, context/task/result continuity and a lazy optional diagnostic-menu binding over #1015. Portable workspace persistence and diagnostic viewer internals had separate scopes. |
| [#928](https://github.com/hexafe/metroliza/issues/928) | Parser-profile/plugin lifecycle consuming the #927 resolver port |
| [#929](https://github.com/hexafe/metroliza/issues/929) | Reviewable OCR extraction consuming #927/#928 contracts |
| [#930](https://github.com/hexafe/metroliza/issues/930) | Database/cache schema migration, backup, integrity and repair |
| [#931](https://github.com/hexafe/metroliza/issues/931) | Canonical typed filter contract and reference in-memory/SQLite conformance |
| [#954](https://github.com/hexafe/metroliza/issues/954) | Report browser and transactional curation after OCR/database/group foundations |
| [#952](https://github.com/hexafe/metroliza/issues/952) | Bounded core import, query and analysis behavior |

### Delivery sequence

1. Characterize the current vertical flow and side effects with #912/#922.
2. Accept #915 domain contracts, the required #917/#920 foundation slices and the #916 headless
   application-service boundary.
3. Reuse the closed #927 import orchestration and parser-resolution/metadata-extraction ports,
   including the deterministic current/reference adapters for the foundational slice.
4. Build on the closed #928 parser lifecycle over the #927 resolver port and the closed #929 OCR
   review/enrichment over those import/parser contracts.
5. Establish #926 workspace schema/services before #945 integrates them into the application shell.
6. Reuse the closed #931 expression/parser/validation/serialization/compiler contracts and their
   reference in-memory/SQLite conformance on the foundational/report slice.
7. Establish #932 grouping/alias identities, preview and serialization before Phase 3 analysis.
8. Reuse closed #930 lifecycle safety and #954 curation over the accepted OCR/database/group contracts.
9. Route the accepted vertical slice through #945 shell/task/context integration.
10. Remove duplicated orchestration after parity, not before.

### Exit criteria

- selected import/analysis workflow runs without starting PyQt;
- domain/application code does not import widgets;
- invalid/missing/excluded/provenance/unit behavior is explicit and tested;
- #927 ports are stable before the #928/#929 lifecycle integrations close;
- parser/OCR/data edits are traceable and transactional;
- #931 reference in-memory/SQLite adapters and the foundational/report slice pass shared filter
  conformance; unfinished Phase 4 adapters do not block #931 closure;
- #932 grouping/alias semantics are stable before #933 descriptive/pairwise analysis begins;
- one versioned workspace can save/reopen the canonical configuration safely;
- #945 consumes #926/#944 rather than redefining workspace or diagnostic contracts;
- progress, cancellation and errors use structured application outcomes;
- existing GUI remains functional through the extracted service.

## 7. Phase 3 — Stable analysis and reporting

### Goal

Deliver supported statistical interpretation and deterministic outputs from one canonical result
model.

### Issues

| Issue | Outcome |
|---:|---|
| [#933](https://github.com/hexafe/metroliza/issues/933) | Group statistics and pairwise comparison v1.0 |
| [#934](https://github.com/hexafe/metroliza/issues/934) | Capability, distribution and risk analysis v1.0 |
| [#935](https://github.com/hexafe/metroliza/issues/935) | Versioned analysis/output presets/templates |
| [#938](https://github.com/hexafe/metroliza/issues/938) | Optional Google conversion with guaranteed local fallback |
| [#903](https://github.com/hexafe/metroliza/issues/903) | Behavior-preserving exporter decomposition |
| [#904](https://github.com/hexafe/metroliza/issues/904) | Bounded dashboard modules and stable browser contracts |
| [#907](https://github.com/hexafe/metroliza/issues/907) | Measured plotstats package boundary |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#917](https://github.com/hexafe/metroliza/issues/917) | One report/result/provenance schema for GUI, HTML and Excel |
| [#936](https://github.com/hexafe/metroliza/issues/936) | Excel export v1.0 |
| [#937](https://github.com/hexafe/metroliza/issues/937) | Offline HTML dashboard v1.0 |
| [#952](https://github.com/hexafe/metroliza/issues/952) | Bounded analysis, rendering and publication behavior |

### Delivery sequence

1. Reuse the closed #917 result/report metadata and method/version/warning contract.
2. Complete #933 descriptive/pairwise analysis over #932 group identities, then extend those scopes
   with #934 capability/distribution/risk analysis.
3. Stabilize #935 presets only after the accepted filter/group/analysis contracts.
4. Split exporter/dashboard concentration through the #903/#904 behavior-preserving seams. Phase 4
   applies the closed #952 envelope to its workflow-specific evidence.
   - #903 completed the local export stage seam, which owns backend outcome normalization and
     final workbook verification. [Extraction record](https://github.com/hexafe/metroliza/pull/1353)
   - Extract summary-sheet write coordination next. `summary_sheet_fill()` is the largest remaining
     method in `export_data_thread.py` at about 1,100 lines and combines chart rendering, layout,
     and worksheet writes.
5. Reuse the closed #936 Excel and #937 offline dashboard contracts over the same result structures.
   #937 records baseline accessibility. #946 hardening and #947 recipes remain downstream.
6. Treat #938 Google conversion as optional post-processing after local workbook validation.
7. Move reusable plots to an external package only chart-by-chart behind parity/rollback.

### Exit criteria

- every displayed metric has documented scope/method/unavailable behavior;
- pooled and per-group values cannot be confused;
- GUI/HTML/Excel values and warnings agree;
- renderers do not recompute domain statistics;
- workbook/dashboard publication is atomic and structurally validated;
- formula/URL-like source text remains safe literal content;
- dashboard opens offline with visible browser/Plotly fallback;
- presets reproduce canonical output settings and detect incompatibility;
- Google failure always identifies a valid local fallback where one was produced;
- structural decompositions reduce blast radius without output drift.

## 8. Phase 4 — Tabular, industrial and realtime product lines

### Goal

Use the stable core contracts to make flat-file, production-cache and realtime workflows first-class
rather than parallel applications.

### Issues

| Issue | Outcome |
|---:|---|
| [#939](https://github.com/hexafe/metroliza/issues/939) | CSV/Excel Summary v1.0 |
| [#940](https://github.com/hexafe/metroliza/issues/940) | Cache-first Oznak/production analytics v1.0 |
| [#941](https://github.com/hexafe/metroliza/issues/941) | Operator-ready realtime monitoring/replay v1.0 |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#952](https://github.com/hexafe/metroliza/issues/952) | Shared performance envelope required before workflow-specific evidence |
| [#919](https://github.com/hexafe/metroliza/issues/919) | Event/time/window/detector/replay architecture contracts |

### Delivery sequence

1. Reuse the closed #931/#936/#937 contracts and the shared #952 performance envelope. Keep
   conformance with the applicable #932/#933/#934 grouping and analysis contracts as those Issues progress.
2. Complete #939 tabular field/execution adapters and run the shared filter/group/analysis and
   workload fixtures against in-memory and SQLite-backed modes.
3. Complete #940 industrial adapters after #939, including cache lifecycle, dynamic fields, source
   freshness, credential separation and the same applicable #931 conformance fixtures.
4. Complete #941 after #940 and #919, then validate deterministic replay, transparent detectors,
   operator review states, restart recovery and honest dashboard freshness.
5. Produce representative load/lag/false-positive/rollback evidence before production use.

### Exit criteria

- in-memory and SQLite-backed tabular modes produce equivalent supported results;
- changed source files/snapshots cannot be mistaken for old data;
- production access is bounded, approved, credential-safe and cache-first;
- dynamic fields survive through local analysis/output;
- replay is deterministic and live/replay share detector interfaces;
- restart preserves monotonic progress without duplicate/lost committed events;
- alerts are explainable and support operator review state;
- dashboard generation time and data-through/freshness are distinct;
- advanced ML remains optional and is evaluated against transparent baselines.

## 9. Phase 5 — Reproducibility, automation and sharing

### Goal

Turn repeatable interactive work into durable, scriptable, reviewable engineering workflows.

### Issues

| Issue | Outcome |
|---:|---|
| [#926](https://github.com/hexafe/metroliza/issues/926) | Complete portable/relinkable workspace lifecycle |
| [#945](https://github.com/hexafe/metroliza/issues/945) | Workspace context and task ownership across interactive and automated flows |
| [#942](https://github.com/hexafe/metroliza/issues/942) | Supported headless CLI |
| [#949](https://github.com/hexafe/metroliza/issues/949) | Run history and reproducibility manifests |
| [#943](https://github.com/hexafe/metroliza/issues/943) | Watched folders and scheduled local jobs |
| [#948](https://github.com/hexafe/metroliza/issues/948) | Approved cross-dataset baselines |
| [#946](https://github.com/hexafe/metroliza/issues/946) | Cross-product accessibility hardening required by reusable visual recipes |
| [#947](https://github.com/hexafe/metroliza/issues/947) | Versioned visual recipes and local annotations |
| [#953](https://github.com/hexafe/metroliza/issues/953) | Portable verifiable evidence bundle |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#944](https://github.com/hexafe/metroliza/issues/944) | Integrated sanitized bundle and selected-incident export. Any additional workflow payloads follow the applicable Issue scope. |
| [#952](https://github.com/hexafe/metroliza/issues/952) | Shared workload, cancellation and cleanup envelope with Linux synthetic evidence. Phase 5 workflows apply it within their own Issue scope. |

### Delivery sequence

1. Complete the portable #926 workspace lifecycle and #945 shell/context integration on the
   accepted Phase 2 foundations.
2. Expose the same services through #942 CLI with stable JSON/exit codes.
3. Establish #949 run identity/manifests and artifact hashes before its downstream consumers.
4. Add #943 watched/scheduled jobs and #948 immutable baselines over the #949 history contract.
5. Complete the Phase 5 #946 accessibility-hardening slice over #937/#945 before #947 reusable
   visual recipes and annotations.
6. Produce #953 portable evidence bundles over #949 manifests with outputs-only default and
   explicit data preview.
7. Apply the already accepted #944/#952 contracts to workflow-specific payloads and evidence.

### Exit criteria

- a canonical workspace reopens/relinks and reproduces supported results;
- CLI and GUI return equivalent domain results;
- automated jobs do not process unstable files or guess through ambiguity;
- restart/locking/quarantine and run manifests prevent hidden partial state;
- history distinguishes changed input/config/method/artifact;
- approved baselines are immutable/versioned and compatible before use;
- evidence bundles verify hashes, work with relative links and exclude credentials/source data by
  default;
- local annotations remain separate from source data.

## 10. Phase 6 — Controlled extensibility and optimization

### Goal

Allow safe extension and measured optimization without recreating uncontrolled module/plugin sprawl.

### Issues

| Issue | Outcome |
|---:|---|
| [#905](https://github.com/hexafe/metroliza/issues/905) | Canonical imports in behavior tests; compatibility tests isolated |
| [#906](https://github.com/hexafe/metroliza/issues/906) | Current finite reviewed security exceptions |
| [#908](https://github.com/hexafe/metroliza/issues/908) | Promote, keep experimental or retire each native candidate |
| [#951](https://github.com/hexafe/metroliza/issues/951) | Versioned parser/analysis/report extension interfaces |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#928](https://github.com/hexafe/metroliza/issues/928) | Declarative parser lifecycle as the controlled extension foundation |
| [#950](https://github.com/hexafe/metroliza/issues/950) | Privacy-reviewed LLM parser-profile generation/repair |
| [#952](https://github.com/hexafe/metroliza/issues/952) | End-to-end performance and resource envelopes |

### Delivery sequence

1. Isolate legacy compatibility tests and enforce decreasing import budgets.
2. Renew/eliminate security findings before expiry.
3. Reuse the closed #928 parser lifecycle and trust levels.
4. Establish #951 parser/analysis/report extension interfaces over #928 and canonical schemas.
5. Closed #950 records optional LLM-assisted generation and repair, with quarantine, deterministic
   validation and explicit approval. Preserve those controls as #951 interfaces evolve.
6. Re-evaluate native candidates against current representative workloads.
7. Retain only extensions/accelerators with ownership, contracts, parity, packaging and maintenance
   rationale.

### Exit criteria

- new implementation uses canonical package paths;
- `modules.*` remains only measured compatibility surface;
- no security exception expires silently;
- declarative and executable extensions have distinct trust policies;
- incompatible extensions fail before execution;
- analysis/report extensions cannot bypass canonical result/statistical contracts;
- LLM output cannot install without deterministic evidence and approval;
- every retained native path has parity, benchmark, fallback and package evidence;
- no default changes solely because a microbenchmark is faster.

## 11. Phase 7 — Stable release and lifecycle closeout

### Goal

Ship a stable, supported product identity and close scope that otherwise remains accidental.

### Issues

| Issue | Outcome |
|---:|---|
| [#920](https://github.com/hexafe/metroliza/issues/920) | Supported OS/architecture/browser, versioning, packaging and release process |
| [#938](https://github.com/hexafe/metroliza/issues/938) | Exact-build optional Google conversion evidence with local fallback |
| [#946](https://github.com/hexafe/metroliza/issues/946) | Keyboard/accessibility baseline and manual smoke |
| [#955](https://github.com/hexafe/metroliza/issues/955) | Contextual help, current manuals and troubleshooting |
| [#956](https://github.com/hexafe/metroliza/issues/956) | Legacy Group Comparison/BOM retain/migrate/remove decisions |
| [#957](https://github.com/hexafe/metroliza/issues/957) | Licensing/activation retain/extract/redesign/remove decision |

**Closed issue records for this phase**

| Issue | Recorded scope |
|---:|---|
| [#901](https://github.com/hexafe/metroliza/issues/901) | Historical exact-build Windows, Google, notices/hashes and legal gates for the June RC2 cycle, closed without a release. |
| [#952](https://github.com/hexafe/metroliza/issues/952) | Shared workload envelope and Linux synthetic resource measurements. Exact-build packaged evidence belongs in [release status](../release_checks/release_status.md). |

### Exit criteria

- stable version/tag/branch strategy replaces ad-hoc RC state;
- supported and unsupported platform/build/browser combinations are explicit;
- one version identity reaches app, packages, native modules, logs, reports and manifests;
- clean build and clean-machine startup/core-flow evidence exists;
- notices/inventory/hashes and legal/release-owner sign-off are recorded;
- canonical desktop flow and dashboard meet the documented keyboard/accessibility baseline;
- manuals/help match the shipped build and known limitations;
- deprecated entry points have migration/removal or explicit retained scope;
- licensing is an intentional supported distribution decision or removed/extracted;
- no P0/release-blocking Issue remains unresolved;
- every shipped feature claimed for the release has closed acceptance evidence.

## 12. GitHub milestones and historical phase mapping

The [development workflow](development_workflow.md#milestones) lists the six active GitHub milestones
configured in [#921](https://github.com/hexafe/metroliza/issues/921). The original proposal below
preserves the historical phase-to-Issue mapping. Use the live milestone links for current assignments.

| Historical milestone proposal | Included phases/issues at that checkpoint |
|---|---|
| **Foundation and branch recovery** | Phase 0: #899, #900, #902, #911, #921, #923, #924, #925 |
| **Reproducible baseline** | Phase 1: #974, #975–#985, #912, #913, #914, #918, #922, initial #917/#920, #944, initial #952 |
| **Stable core and reporting** | Phases 2–3: #915–#917, #926–#937, #903, #904, #907, #954 |
| **Tabular and industrial analytics** | Phase 4 tabular/industrial: #939, #940, relevant #931/#932/#952 |
| **Realtime analytics MVP** | #919, #941, realtime parts of #937/#944/#952 |
| **Automation and reproducibility** | Phase 5: #942, #943, #946–#949, #953, complete #926 |
| **Extensibility and performance** | Phase 6: #905, #906, #908, #950–#952 |
| **1.0 release hardening** | Phase 7: #901, #920, #946, #955–#957 and all selected feature gates |

## 13. Prioritization policy

When priorities conflict, use this order:

1. Incorrect result, data loss/corruption, secret exposure or unsafe production access.
2. Untrusted release/branch/build state and missing reproducibility evidence.
3. Migration, diagnostic, cancellation and rollback gaps.
4. Architecture blockers affecting multiple committed outcomes.
5. Primary user workflow friction and accessibility blockers.
6. Measured end-to-end performance bottlenecks.
7. New analytical/output/automation capability.
8. Optional integration, extensibility, experimental ML and polish.

Priority labels:

- **P0** — product/release/development state cannot be trusted safely without resolution;
- **P1** — important integrity, security, release or primary-workflow outcome;
- **P2** — valuable capability with a safe workaround or no immediate release block;
- **P3** — experiment/polish; schedule only after higher gates and evidence permit.

## 14. Backlog intake and decomposition

A Feature Issue must include:

- current maturity and evidence;
- user problem/persona;
- concrete target outcome;
- scope and non-goals;
- testable acceptance criteria;
- dependencies and compatibility/migration impact;
- data/privacy/security boundary;
- failure, cancellation, partial-success and rollback/fallback behavior;
- required validation tier.

A tracking Issue is decomposed into reviewable implementation Issues/PRs. One implementation PR
has one primary outcome. Research work is time-boxed and ends in go, defer or reject evidence.

## 15. Explicitly deferred or rejected-by-default scope

The following do not enter implementation without separate approved Issues and product/data
boundaries:

- cloud/SaaS multi-tenancy;
- collaborative network editing;
- automatic external upload or telemetry;
- arbitrary production DB writes;
- automatic machine/process actuation;
- unrestricted plugin marketplace;
- AI-generated engineering decisions without deterministic evidence/human approval;
- broad UI toolkit rewrite;
- native rewrite by adjacency rather than profiling;
- encryption claims based only on packaging into a ZIP;
- permanent support for every accidental legacy behavior.

## 16. Roadmap maintenance

The Product/architecture maintainer reviews this roadmap monthly and each release cycle, whichever
comes first. The next review is due 2026-12-30 or at the next release-cycle review if earlier.

1. compare this roadmap with open/closed Issues and #925;
2. verify repository/branch/release snapshot values;
3. mark closed outcomes as recorded scope or disposition, and link release evidence or the archive;
4. create/decompose newly approved Issues;
5. check that every active capability maps to the feature catalog;
6. review blocked/dependency chains and limit parallel work;
7. verify security exception dates and manual release gates;
8. update `Last reviewed` and `Next review` in the same PR.

The roadmap is not a second task tracker. GitHub Issues hold work; this document explains sequence,
product gates and dependencies.
