| k | Configuration | parse schema | origin verify | cert status | attributes | pe roundtrip | pe server eval | grant open | plan check | cmd check | translate | ocpp roundtrip | audit |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | B0: mTLS, schema validation, OCPP | 112 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 24 | 1659 | 48 |
| 1 | B1: B0 + allow-list | 112 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 1658 | 48 |
| 1 | ZT: no certificate status check | 111 | 142 | 7 | 34 | 873 | 229 | 105 | 8 | 5 | 33 | 1782 | 62 |
| 1 | ZT: stapled OCSP response | 111 | 142 | 168 | 34 | 881 | 231 | 105 | 8 | 5 | 33 | 1788 | 62 |
| 1 | ZT: OCSP cache (TTL 10 s) | 111 | 142 | 25 | 34 | 873 | 229 | 106 | 8 | 5 | 33 | 1781 | 62 |
| 1 | ZT: OCSP query per request | 111 | 142 | 930 | 40 | 886 | 236 | 104 | 8 | 5 | 33 | 1826 | 64 |
| 1 | ZT: stapled, PE embedded | 112 | 142 | 168 | 34 | 205 | 182 | 87 | 7 | 5 | 24 | 1765 | 62 |
| 10 | B0: mTLS, schema validation, OCPP | 118 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 33 | 10088 | 60 |
| 10 | B1: B0 + allow-list | 118 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 10098 | 60 |
| 10 | ZT: no certificate status check | 118 | 164 | 8 | 40 | 1002 | 263 | 114 | 33 | 55 | 41 | 10719 | 77 |
| 10 | ZT: stapled OCSP response | 118 | 164 | 183 | 39 | 1010 | 264 | 113 | 33 | 55 | 41 | 10727 | 75 |
| 10 | ZT: OCSP cache (TTL 10 s) | 118 | 164 | 28 | 40 | 1007 | 263 | 114 | 33 | 55 | 41 | 10720 | 77 |
| 10 | ZT: OCSP query per request | 118 | 164 | 986 | 44 | 992 | 263 | 109 | 33 | 55 | 40 | 10776 | 77 |
| 10 | ZT: stapled, PE embedded | 118 | 164 | 184 | 39 | 229 | 205 | 93 | 31 | 54 | 31 | 10678 | 76 |
| 50 | B0: mTLS, schema validation, OCPP | 123 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 54 | 43905 | 89 |
| 50 | B1: B0 + allow-list | 123 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 31 | 43774 | 88 |
| 50 | ZT: no certificate status check | 123 | 176 | 8 | 50 | 1152 | 310 | 132 | 142 | 269 | 60 | 46540 | 103 |
| 50 | ZT: stapled OCSP response | 123 | 176 | 189 | 48 | 1155 | 311 | 131 | 142 | 269 | 60 | 46518 | 99 |
| 50 | ZT: OCSP cache (TTL 10 s) | 123 | 176 | 30 | 50 | 1155 | 311 | 132 | 142 | 269 | 60 | 46573 | 103 |
| 50 | ZT: OCSP query per request | 123 | 176 | 1025 | 53 | 1124 | 308 | 126 | 141 | 269 | 59 | 46570 | 103 |
| 50 | ZT: stapled, PE embedded | 123 | 176 | 188 | 48 | 279 | 254 | 109 | 137 | 266 | 49 | 46525 | 103 |
