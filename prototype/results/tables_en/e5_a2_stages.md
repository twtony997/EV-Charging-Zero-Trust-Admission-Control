| Configuration | parse schema | origin verify | cert status | attributes | pe evaluate | compose | audit |
|---|---|---|---|---|---|---|---|
| B0: mTLS, schema validation | 143 | 0 | 0 | 0 | 0 | 113 | 26 |
| B1: B0 + allow-list | 143 | 0 | 0 | 0 | 0 | 95 | 28 |
| ZT: no certificate status check | 142 | 142 | 7 | 33 | 59 | 95 | 38 |
| ZT: stapled OCSP response | 142 | 142 | 168 | 33 | 60 | 96 | 40 |
