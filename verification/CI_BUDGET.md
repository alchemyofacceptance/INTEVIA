# Operating the INTEVIA CI budget

The Vision Chamber (VC) owns one refresh per completed unit at the next unit's P0 while design continues (GS, GX, practice 335). An intermediate landing does not owe a refresh. CI reports price age. No timer or ancestry rule forces that review. Keep the accepted main run, original LAND transcript, jobs, timings, receipt, independent comparison and reviewed refresh commit together as the P0 record. Normal review and Human acceptance still apply.

## Which figures decide what?

| Measure | Internal rule | Meaning |
|---|---|---|
| L1 | Each part strictly under 2,100 s | Job start to completion, including setup and teardown |
| L2 | Entire attempt strictly under 2,700 s | Earliest job creation within that attempt to final job completion, including queueing and serial work |
| Overall ceiling | One hour, practice 322 | The stricter L1 and L2 checks still apply. A workflow timeout is not evidence of compliance. |
| Planning price | 810,000 ms per part | Strictly greater triggers a warning under GX. The price is a sum of test charges. |
| Hard price | 950,000 ms per part | A greater projected price stops v1.7 before a new push. |
| Suite capacity | 17 × 810,000 = 13,770,000 ms | A greater projected total stops v1.7 even when no individual part is over hard. |
| Placement | 1 through 17 nonempty parts | Both maps, workflow matrix and selector denominator must agree. Review both kit bounds if policy changes. |

GitHub's [Actions limits](https://docs.github.com/en/actions/reference/limits) allow six hours per hosted job and 256 jobs from a matrix per workflow run. Standard hosted concurrency is 20 jobs for Free, 40 for Pro and 60 for Team. These are account limits, not a reservation for this workflow. Ten parts plus budget, combine and styles give 13 jobs, not all concurrent. Twelve parts give 15. Other runs can consume slots. [GitHub billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) makes standard hosted runner compute free for public repositories. Larger runners and storage have separate rules. External limits checked 8 December 2026. They do not relax our operating clocks.

## Prices and additions

The event base supplies policy and inventory. The PR base or previous main head on push can be newer than the measured commit. The driver prints commit, run, attempt, first-parent distance through the event base and strictly intervening commits. One direct child means distance one and zero strictly between. These are landing proxies on a one-commit fast-forward line. A multi-commit push can overcount. An unavailable source produces an age notice. Do not infer elapsed units from commit distance. Check the P0 record for a missed unit.

The candidate supplies the kept roster and placement. In ci_budget.calculate an existing ID keeps its main charge. A new ID with reviewed same-run timing uses the measured ratio, rounded upward. Without that evidence a new ID costs 45,000 ms under ci_budget_policy.json. Removed IDs are reported separately. Until refreshed, unmeasured additions from successive landings accumulate. ci_budget_decision.decide_ci keeps known charges separate from projections. Hosted CI's hard and capacity verdict uses priced IDs. Its projection includes fallback. Push kit v1.7 uses the complete projection, including any supplied calibration, for the GX checks. Inspect both totals and the fallback count.

The split at 1f06025 has 1,261 IDs and 174 modules. At unchanged prices every part fits one new unmeasured method. Two in any single part add 90,000 ms and cross target in all ten cases. At these prices each individual part can accept four unmeasured additions under the hard limit. A fifth costs 225,000 ms in total and takes even the lightest part to 953,342 ms. The suite has 2,325,792 ms before capacity, enough for 51 such charges. The 52nd takes the suite to 9,734,208 ms. These are separate constraints. Keeping this exact placement permits at most 40 additions if every part uses all four. A fifth in one part can stop a push much earlier. Any measured additions or removals change the arithmetic.

The issuer distinguishes an invalid price (missing positive integer milliseconds) from a valid price above hard. Check the former against the admission data and the latter against the part totals and placement. A target warning alone does not bar a push.

| Part | Current ms | To target ms | Margin after one addition (ms) | To hard ms |
|---:|---:|---:|---:|---:|
| 1 | 747,854 | 62,146 | 17,146 | 202,146 |
| 2 | 749,583 | 60,417 | 15,417 | 200,417 |
| 3 | 730,833 | 79,167 | 34,167 | 219,167 |
| 4 | 730,718 | 79,282 | 34,282 | 219,282 |
| 5 | 750,000 | 60,000 | 15,000 | 200,000 |
| 6 | 747,497 | 62,503 | 17,503 | 202,503 |
| 7 | 749,704 | 60,296 | 15,296 | 200,296 |
| 8 | 728,362 | 81,638 | 36,638 | 221,638 |
| 9 | 728,342 | 81,658 | 36,658 | 221,658 |
| 10 | 731,315 | 78,685 | 33,685 | 218,685 |

## Reading the capability pilot

Use one accepted main push attempt per run, in part-number order. For each stable placement, subtract each part's own mean from each job duration, sum squared residuals and divide by N × (n − 1), where N counts parts and n counts complete runs. The square root is pooled within-part sigma. Each part reports its mean, maximum, mean + 3 sigma and the upper one-sided index called Cpk here, (2,100 − mean) / (3 sigma). Use the actual whole-attempt durations and their own sample standard deviation for the same comparison with 2,700. Never substitute the slowest part for L2.

HA requires five accepted main runs on this placement before any part can be classified, and five complete attempt clocks on this placement before L2 can be classified. Count each main run once. Carry observations across units while the placement remains the same. An inventory-only refresh does not reset the series. Report the current n and minimum separately. At n below five the status is provisional, even if earlier placements supply a precise pooled sigma. At n zero no part has an observed mean. A missing L2 clock never borrows the L1 count.

Once eligible, below 1.67 warn and below 1.33 report a breach. Equality at 1.33 warns, equality at 1.67 clears. Counts below 30 still carry a small-sample notice. A breach requests a tighter proposal. It never refuses CI or a push. Zero dispersion or insufficient degrees of freedom do not supply a usable index.

For n below five read “not distinguishable at n = …” beside the estimate. For an eligible Cpk estimate C, display an approximate 95% range C ± 1.96 × sqrt(1/(9n) + C²/(2ν)). The first term comes from uncertainty in the mean and the second from uncertainty in the estimated standard deviation. Use pooled within-placement degrees of freedom ν for L1 and n − 1 for L2. This first-order approximation assumes independent, nearly normal observations with a stable scale. Right skew, correlated runners and a small n can make the range unreliable. It is neither a tail guarantee nor a new trigger. Compare maxima and review unusual clocks.

The VC's 8 December series, before the new split, contains seven ten-part runs. Across four main pushes and three PRs the 70 job times average 1,042.54 s and span 740–1,540 s. Pooled sigma is 202.02 s. Mixed part Cpk ranges from 1.60 to 1.93. On 8769c53, part 10's per-test sum differed from 660,213 ms on main to 1,204,198 ms on the PR. Mixing these populations would change the signal.

The main-only sample uses 47950687516, 47961622451, 48052901733 and 48064426713. The excluded PRs are 47957017814, 48046329001 and 48059851915. The four pushes average 1,073.28 s and pooled sigma is 210.50 s. The following figures are provisional historical observations. Start a new series on a new map.

| Part | Mean s | Mean + 3 sigma s | Maximum s | Cpk | HA status and uncertainty |
|---:|---:|---:|---:|---:|---|
| 1 | 923.25 | 1,554.76 | 1,131 | 1.863 | Provisional, not distinguishable at n = 4 |
| 2 | 1,232.25 | 1,863.76 | 1,508 | 1.374 | Provisional, not distinguishable at n = 4 |
| 3 | 1,095.00 | 1,726.51 | 1,351 | 1.591 | Provisional, not distinguishable at n = 4 |
| 4 | 1,041.00 | 1,672.51 | 1,309 | 1.677 | Provisional, not distinguishable at n = 4 |
| 5 | 1,210.00 | 1,841.51 | 1,425 | 1.409 | Provisional, not distinguishable at n = 4 |
| 6 | 1,062.00 | 1,693.51 | 1,274 | 1.644 | Provisional, not distinguishable at n = 4 |
| 7 | 1,229.75 | 1,861.26 | 1,430 | 1.378 | Provisional, not distinguishable at n = 4 |
| 8 | 1,011.75 | 1,643.26 | 1,283 | 1.723 | Provisional, not distinguishable at n = 4 |
| 9 | 981.25 | 1,612.76 | 1,370 | 1.772 | Provisional, not distinguishable at n = 4 |
| 10 | 946.50 | 1,578.01 | 1,100 | 1.827 | Provisional, not distinguishable at n = 4 |

Only 47961622451 and 48064426713 supply whole clocks here, 1,335 and 1,537 s. L2 n = 2, mean 1,436 s, sigma 142.84 s, mean + 3 sigma 1,864.51 s, Cpk 2.950, provisional and not distinguishable at n = 2. This is insufficient evidence of stability. The mixed slowest-job statistic of 1,812 s is a different quantity.

## P0 procedure

1. Select the accepted final main attempt. Compare the retained run and complete jobs response, including attempt, head, exact names and outcomes. Run the reviewed ci_refresh.py propose command on that source and its staged receipt: the run and jobs records, the budget artifact and the 17 small timings artifacts LAND stages; the large S015 evidence stays on GitHub (C1-961). Obtain the receipt digest from the original LAND transcript by file. Independently compare every byte of the inventory-only direct child with COMPARE_REFRESH.py before acceptance. Never refresh a refresh. The original source's part assignments may differ from older prices. Compare the new inventory with that source's actual budget projections. Keep v1.6 until the reviewed issue of v1.7.
2. Assemble the main-only series outside the checkout from accepted job records. Keep raw records and attempt provenance alongside it. The series is a reviewed transcription, not independent proof. Use scope_sha256 of the LF-normalized scope, integer parts and a runs array. Each row has run (positive integer), event "push", branch "main", seconds (one positive elapsed time per part) and attempt_seconds (whole clock or null). Reject mixtures of placements during review. A sample for two parts is shown below.
3. Use a clean checkout of the verified refreshed main and confirm the inventory digest, scope and policy. Run the commands below with approved input paths. A bad history produces an advisory notice. Do not count a missing estimate as clear. Preserve the history, command output and proposed files with the P0 record.
4. An eligible capability breach, a part over hard, or a total over capacity opens automatic review. The VC or Human Governor can also request packing explicitly. A price warning alone keeps placement. On breach the search prefers a strictly lower peak and aims for at least 60,000 ms of planning margin where feasible. That is a packing heuristic, not a conversion between elapsed seconds and charges. Prefer fewer moves within a part count, then lower peak. Review any unresolved overload inside a module. If L2 alone is low, investigate the queue and serial stages before adding parts. No tighter candidate proves recovery to 1.67 until measured. Never treat a planning miss as authority to remove coverage.
5. Inspect SPLIT.json and the proposed verification/ci_scope.json and .github/workflows/s015-verification.yml together. Check LF versus Windows working bytes before comparing. Apply any approved split in its own reviewed change. Reprice the full discovered roster and require new evidence on the changed map. Never mix a split with the inventory-only refresh. The generator writes only to a fresh destination outside the checkout. It does not authenticate main, install changes or push.

```json
{"scope_sha256":"REPLACE_WITH_REVIEWED_DIGEST","parts":2,"runs":[{"run":101,"event":"push","branch":"main","seconds":[900,950],"attempt_seconds":1100}]}
```

```text
python -I -B -S verification/ci_refresh.py propose STAGE SOURCE_SHA RUN ATTEMPT OUTPUT --receipt-sha256 RECEIPT_DIGEST
python -I -B -S verification/ci_capability.py HISTORY
python -I -B -S verification/ci_split.py FRESH_OUTPUT --history HISTORY
python -I -B -S verification/ci_split.py OTHER_FRESH_OUTPUT --history HISTORY --repack VC
```

The second split command explicitly requests a repack. Use --repack HG for a Human Governor request. Both options record the declared requester in requested_by and the triggers in pack_reasons. The label is for audit and does not authenticate the operator. Keep the request with the P0 evidence. Without a request or eligible trigger, retain the placement. An over-capacity suite cannot fit by rearrangement because the sum is invariant. The console reports the total and capacity. Bring the excess to review.

When a kept part exceeds 950,000 ms, try normal packing first. If the target cannot be met, allow a warning-only placement under hard. Try seeded and full LPT up to the maximum and then search distinct bin loads at the maximum feasible number of nonempty parts. Any smaller feasible solution can be subdivided up to that number without increasing a load. Oversized indivisible modules and an exhausted search have separate causes. This last search can take exponential time. An interrupted search proves nothing. When a requested or capability-driven search misses but the current map fits hard and capacity, keep it for review. Reprice any proposal independently.

An ordinary exact revert names the undone commit on the console and follows ordinary review. It receives no repair privilege. For GO1 and GO2 use the reviewed repair preflight outside the candidate. GO1 requires every touched migration path in the direction, a reversible exact rollback, a full failed retry, no successful attempt and one-use Human direction. GO2 requires the original successful main attempt and one inventory-only correction. Stop if the evidence chain is unavailable. No pilot statistic overrides these conditions.

### Choose the exact count (IV)

The default layout is 17 populated parts. To step down, use a fresh output folder and change 17 to the required count, for example 16. The range is 1 to 17 and never above policy max_parts. The current count requests a rebalance too. Without --parts the automatic path above is unchanged. Use the reviewed source tree matching the current tests and scope. Run the updated generator with the current workflow before switching its matrix.

```text
python -I -B -S verification/ci_split.py FRESH_OUTPUT --parts 17 --roster CI_BUDGET.json ROSTER_SHA256 --source-tree TREE --timings-out TIMINGS_OUT.json --timings-sha256 TIMINGS_SHA256 --box-summary SUMMARY.json --summary-sha256 SUMMARY_SHA256
python -I -B -S verification/ci_split.py ANOTHER_FRESH_OUTPUT --parts 16
```

Use the first form for the capacity landing. Supply the reviewed hosted budget record for the source, its independently verified digest and the matching Git tree. It supplies kept IDs and placements, never prices. Use it where local discovery cannot import every module. Check that no test or membership change intervened. Without --roster the gate discovers the suite locally. When every kept ID is priced, the box arguments are unnecessary. A roster still needs --source-tree.

Every missing price requires a matching box observation and the push kit’s positive FQ controls in that same run. The box summary and both digests bind the run. Previously priced IDs outside the kept roster contribute nothing. Compare SPLIT.json with the local admission, including measured_ms, ratio and removed_ids. The exact path ranks nonempty seeded and full LPT trials by peak then moves, with exact hard-limit recovery at that count if necessary. Target excess warns. Hard or suite capacity excess refuses.

**Split first, refresh after, alone.** Apply the proposed scope and workflow together, preserving the 60-minute part guard. Keep ci_timings.json byte-identical for this landing. Following verified main success, rebuild from that main attempt and submit ci_timings.json alone as its direct child at the same count and placement. Check the new prices with the push kit before submitting.

## Reviewing proposals and issuing kits

The generator reads the local inventory. On a move it writes timing_source from that input. On a keep it preserves the earlier placement annotation. The pricing source of record is the independently checked inventory. Compare the workflow proposal to the Git blob in LF form. A working copy with CRLF may differ byte for byte. Keep the policy maximum, selector, refresh, history, push-kit, WATCH and LAND bounds at seventeen together (ruling IV, 9 December 2026). Changing that maximum requires a coordinated review of capacity, the matrix, clocks, kits and fixtures.

SPLIT.json uses post_breach_aim_ms for the post-breach packing aim and target_gap_ms for actual target minus peak. A retained placement can have less than the aim or negative target margin. Search tries smaller part counts first. A qualifying full repack at the current count can therefore move more modules than a larger matrix would. Compare disruption and queueing cost before approving it.

After acceptance, retain the eleven-part WATCH and LAND rehearsal evidence with their issue record. The Human Governor held this unit’s refresh under HC. After the reviewed Windows fix lands and the Windows push rehearsal passes, issue only the reviewed v1.7 script that matches the checkout byte for byte. Rebase in-flight units before use. A check-only or commit-only result does not price a push. For a new push, inspect the warning and suite lines, admission digest, verified remote head and final record. After interruption, retry the identical unit with its retained evidence. If the remote has the exact commit, recovery requires its pre-push admission. Never reconstruct approval after the fact.

## Pricing a proposed placement before its first run

This pilot uses main pushes only. A PR and a push at the same commit can have different execution conditions. Pooled within-part sigma is 210.504 s for the four named main runs versus 202.02 s for all seven. Treat the latter only as a sensitivity comparison. The maximum column above shows tail exposure. A symmetric capability index can hide right skew.

Use the ten pre-split part totals from the accepted 48052901733 inventory as a common workload scale for the four corresponding ten-part clock series. Only that run has complete directly paired prices in this evidence. This is a retrospective calibration. The other three vectors are reference workloads, not measured prices for those runs. Do not use the four-run fit as independent validation. With x = part charge in ms / 1,000 and y = elapsed job seconds, ordinary least squares gives

    predicted seconds = 654.490490 + 0.566368312 × x

The intercept estimates fixed overhead. It is extrapolated well outside the observed price range of 660.000 to 830.047 s. **Provisional, n = 4 main runs under 30**, 40 correlated job observations, RMSE 209.59 s, R² 0.0309. The directly matched run alone gives 91.007 + 1.203500 × x, RMSE 19.63 s across ten parts, n = 1 run. The difference and low explanatory power argue against using either fit to refuse a push. Refit on reviewed placements and compare predictions with later observations.

Signed residuals in seconds, observed minus predicted, rounded to one decimal.

| Main run | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 47950687516 | -237.6 | +281.8 | +258.7 | -102.6 | +310.0 | +151.0 | +302.3 | +244.4 | -160.5 | -248.4 |
| 47961622451 | -352.6 | -119.2 | -162.3 | +252.4 | -99.0 | -107.0 | -3.7 | -106.6 | -297.5 | -9.4 |
| 48052901733 | +6.4 | -69.2 | -152.3 | -109.6 | -78.0 | -48.0 | -87.7 | -144.6 | -99.5 | -141.4 |
| 48064426713 | -221.6 | +398.8 | +322.7 | -102.6 | +331.0 | -240.0 | +337.3 | -100.6 | +332.5 | +71.6 |
| Matched only, 48052901733 | +41.0 | -17.1 | -9.3 | +1.6 | -8.9 | -11.5 | -17.3 | -13.2 | +33.2 | +1.4 |

Use the forecast in place of the mean for a proposed part. Use the pooled within-part sigma, not the fit RMSE. Report forecast + 3 sigma and (2,100 − forecast) / (3 sigma). Flag extrapolation. Forecasts never enter observed means or trigger another move. The whole-attempt clock includes queueing and serial work. It cannot be inferred by summing or taking the maximum of these forecasts.

| New part | Charge ms | Predicted s | Plus 3 sigma s | Predicted Cpk, provisional and not distinguishable at n = 0 |
|---|---:|---:|---:|---:|
| 1 | 747854 | 1078.05 | 1709.56 | 1.618 |
| 2 | 749583 | 1079.03 | 1710.54 | 1.617 |
| 3 | 730833 | 1068.41 | 1699.92 | 1.634 |
| 4 | 730718 | 1068.35 | 1699.86 | 1.634 |
| 5 | 750000 | 1079.27 | 1710.78 | 1.616 |
| 6 | 747497 | 1077.85 | 1709.36 | 1.619 |
| 7 | 749704 | 1079.10 | 1710.61 | 1.617 |
| 8 | 728362 | 1067.01 | 1698.52 | 1.636 |
| 9 | 728342 | 1067.00 | 1698.51 | 1.636 |
| 10 | 731315 | 1068.68 | 1700.20 | 1.633 |

All ten forecasts are provisional. They cannot warn or breach on observed capability. No accepted observation on the new map is supplied here.

## History and ranking at the next P0

Run ci_split.py only from a clean, verified main checkout. Preserve each placement as one reviewed group with its scope hash, part count, runs and optional reference_ms array in part order plus reference_run. The current group may start with runs equal to []. Put earlier groups in a flat previous array. Use MAIN_SAMPLE.json for the earlier placement and AFTER_SPLIT.json for the first forecast on the current placement. Keep a single reference price scale within each group. Do not attach old part means, maxima or L2 clocks to new work.

Compute the residual sum of squares about each placement’s own part means, add these sums and divide by the sum of N × (n − 1) across groups with at least two runs. Take the square root. The initial 30 degrees of freedom come from the four named pushes. A change of N therefore preserves pooled sigma while current per-part n and means restart. Current n = 0 means no observed Cpk. Review comparability before carrying dispersion across infrastructure changes.

On the capability route, GU and HA keep the map until an eligible observed Cpk falls below 1.33. Eligible values below 1.67 warn. On breach require a strictly smaller peak and try for POST_BREACH_AIM_MS of 60,000 below target. This packing aim is independent of both GU levels. Prefer solutions reaching that aim, then smaller N, then fewer moves, then lower peak and deterministic map order. If none reaches the aim, apply that ranking to tighter target-fitting trials. This is my proposed ranking pending review. It avoids an extra job when an existing count can provide the same planning margin, at a potentially high cost in moved modules. Review that cost before landing.

| Stress on current module charges | No breach | With breach, expected N | Expected moves |
|---|---|---:|---:|
| All +8.01% | Keep | 11 | 39 |
| Part 5 +9% | Keep | 10 | 147 |
| Part 5 +20% | Keep | 11 | 5 |

These are VC-confirmed replay expectations from the earlier generator, with the breach supplied separately in the new fixture. Round each scaled module once to integer milliseconds. The 147-move case merits explicit comparison with one additional job. No stress factor is itself a capability observation. The historical replay supplies a synthetic breach for reproducibility. Its pack_reasons field describes the replay input, not a claim about the original landing.

## Local push discovery on Windows

HD permits the push kit to recover a failed import only for the same regular test file at the same path. Its base blob, candidate blob and local bytes must agree exactly, including line endings. Each Local discovery line gives the module, full unit base and ID count. A new, renamed or edited module must import. If the module has no base prices, stop and resolve the import. Do not install build tools to work around this rehearsal.

The admission records the restored modules and SHA-256 of the base timing inventory. For those modules, all IDs, source parts and charges come from that inventory. The checkout inventory stays pinned separately and supplies all other prices. Scope and explicit placement still determine the candidate part. Collection guards, calibration and both refusal limits still apply. Direct probes and hosted CI refuse failed imports. A local price does not prove that a test ran.
