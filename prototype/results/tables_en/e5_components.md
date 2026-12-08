| Component | n | Median (ms) | p95 | p99 | Mean | Median per run (ms) | Remark |
|---|---|---|---|---|---|---|---|
| mTLS handshake, new TCP connection (TLS 1.3) | 1500 | 2.034 | 2.261 | 2.378 | 2.036 | 1.948, 1.976, 1.935, 2.105, 2.098 | TLSv1.3 TLS_AES_256_GCM_SHA384 |
| mTLS handshake, new TCP connection (TLS 1.2) | 1500 | 3.033 | 3.336 | 3.454 | 3.036 | 2.918, 2.961, 2.949, 3.147, 3.081 | TLSv1.2 ECDHE-ECDSA-AES256-GCM-SHA384 |
| OCPP session establishment: TCP + mTLS + WebSocket upgrade | 500 | 4.320 | 4.796 | 5.196 | 4.326 | 4.205, 4.358, 4.195, 4.262, 4.442 |  |
| BootNotification round trip on a new session | 500 | 1.404 | 1.715 | 2.513 | 1.454 | 1.381, 1.439, 1.384, 1.363, 1.492 |  |
| OCSP query round trip (HTTP, keep-alive, nonce) | 5000 | 0.462 | 0.588 | 0.699 | 0.476 | 0.451, 0.467, 0.444, 0.464, 0.478 |  |
| OCSP response verification (online, with nonce) | 5000 | 0.151 | 0.184 | 0.221 | 0.155 | 0.148, 0.150, 0.144, 0.152, 0.158 |  |
| Stapled OCSP response verification (no network) | 5000 | 0.088 | 0.115 | 0.173 | 0.093 | 0.087, 0.087, 0.087, 0.088, 0.089 |  |
| OCSP responder service time (build and sign response) | 5005 | 0.135 | 0.171 | 0.211 | 0.139 | 0.133, 0.136, 0.130, 0.135, 0.140 |  |
| PE decision with grant issuance (inside the PE process) | 132000 | 0.269 | 0.346 | 0.408 | 0.274 | 0.271, 0.269, 0.269, 0.265, 0.270 |  |
