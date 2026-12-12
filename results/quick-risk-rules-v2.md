# Quick result: risk-rules-v2 vs risk-rules-v1

164 cases: 82 with a later incident (42 severe), 82 clean. Fast mode, holdout excluded.

| Metric | Baseline | New | Change | Verdict |
| --- | --- | --- | --- | --- |
| Lift over guessing | 22% | 26% | +3 pp | within noise |
| Weighted detection | 40% | 67% | +28 pp | significant |
| Caught, severity 4-5 | 50% | 79% | +29 pp | significant |
| Caught, severity 1-3 | 22% | 50% | +28 pp | significant |
| False alarm rate | 17% | 41% | +24 pp | significant |
| Comments per clean PR | 0.38 | 0.67 | +0.29 | significant |
| Verified catch | 20% | 28% | +9 pp | within noise |
| Cost per 1000 PRs | $0.00 | $0.00 | +$0.00 | within noise |
| Seconds per PR | 0.00 | 0.00 | -0.00 | within noise |

Changed cases (43):
- 13378ad95206  new false alarm  (clean)
- 20d575b10160  new false alarm  (clean)
- 3b4a5b9f97f1  new false alarm  (clean)
- 4e249d11a6e5  new false alarm  (clean)
- 65effbdb1017  new false alarm  (clean)
- 6c08dba51766  new false alarm  (clean)
- 6c120508b644  new false alarm  (clean)
- 77b88fe621bb  new false alarm  (clean)
- 8e6ea1d153a8  new false alarm  (clean)
- a0a765ddeb50  new false alarm  (clean)
- b8759093d8ea  new false alarm  (clean)
- c0beff21239e  new false alarm  (clean)
- c3a23aa02faa  new false alarm  (clean)
- ddb852941591  new false alarm  (clean)
- e7e8eb44a30b  new false alarm  (clean)
- ec13e801b820  new false alarm  (clean)
- edf184dd067e  new false alarm  (clean)
- efb7f9ced2dc  new false alarm  (clean)
- f8092ee9adaf  new false alarm  (clean)
- fdfa97fb166e  new false alarm  (clean)
- 0e656c02fe94  now catches  (severity 4)
- 1f643c28b5f2  now catches  (severity 4)
- 2128a7371373  now catches  (severity 4)
- 325d7710ce9f  now catches  (severity 4)
- 3b3f38b3b09b  now catches  (severity 4)
- 3cafb783f3f7  now catches  (severity 4)
- 626d77e52a3f  now catches  (severity 4)
- 8d67e16493c9  now catches  (severity 4)
- a16eedcf9c69  now catches  (severity 4)
- ae91ecf6a103  now catches  (severity 4)
- ca2be7724e12  now catches  (severity 4)
- e44e8327d3d8  now catches  (severity 4)
- 40b5b1596f75  now catches  (severity 3)
- 55d89e25f411  now catches  (severity 3)
- 595a2abb58e0  now catches  (severity 3)
- 764af7a3d6c0  now catches  (severity 3)
- 7ba6ebe9149a  now catches  (severity 3)
- b731e8841558  now catches  (severity 3)
- dcb3ad3319ca  now catches  (severity 3)
- fbd16438f46b  now catches  (severity 3)
- 4c7585813558  now catches  (severity 2)
- 64cea1e48f28  now catches  (severity 2)
- 7c318a8bdd66  now catches  (severity 2)
