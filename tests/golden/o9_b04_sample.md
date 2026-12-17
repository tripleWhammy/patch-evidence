<!-- patch-evidence -->
**Patch Evidence: warn.** 1/2 new tests fail on base and pass on head; tests cover 62.5% of changed lines; 7/18 mutants survived; behaviour changes: 1
- `diff.units` pass
- `tests.delta` pass: 0 newly failing, 0 flaky
<details><summary><code>tests.fail_to_pass</code> warn: 1 of 2 new or changed tests fail on base and pass on head</summary>

| Test | Result |
|---|---|
| tests.test\_calc::test\_add | fails on base, passes on head |
| tests.test\_calc::test\_twice | already passes on base |

</details>
<details><summary><code>coverage.changed_lines</code> warn: 5 of 8 changed lines covered</summary>

| File | Lines |
|---|---|
| src/calc.py | 40-42 |

</details>
<details><summary><code>mutation.changed_lines</code> warn: 7 of 18 mutants survived</summary>

| File | Line | Operator |
|---|---|---|
| src/calc.py | 42 | cmp:&lt;→&lt;= |

</details>
<details><summary><code>differential.behaviour</code> warn: 1 of 1 compared units show a behaviour change</summary>

| Unit | Input | Base | Head |
|---|---|---|---|
| calc.add | a=0, b=1 | -1 | 1 |

</details>

- `properties.proposed` skipped: stage disabled

Base `aaaaaaaaaa`, head `bbbbbbbbbb`. Digest `sha256:f7f03ec732965d373e43de5fe53273106cf37523c21052fa8f3e1e5210f29e0a`.
