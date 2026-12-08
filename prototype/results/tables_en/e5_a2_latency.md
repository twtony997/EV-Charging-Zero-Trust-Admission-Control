| Configuration | n | Median end-to-end | p95 | p99 | Median sum of gate stages | p95 | p99 | Median increment over B0 | P95 increment | P99 increment |
|---|---|---|---|---|---|---|---|---|---|---|
| B0: mTLS, schema validation | 10000 | 0.846 | 1.069 | 1.302 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| B1: B0 + allow-list | 10000 | 0.848 | 1.079 | 1.317 | 0.020 | 0.024 | 0.031 | 0.003 | 0.010 | 0.015 |
| ZT: no certificate status check | 10000 | 1.101 | 1.357 | 1.645 | 0.242 | 0.291 | 0.345 | 0.255 | 0.289 | 0.343 |
| ZT: stapled OCSP response | 10000 | 1.272 | 1.550 | 1.920 | 0.406 | 0.480 | 0.564 | 0.426 | 0.482 | 0.618 |
