"""A1/A2 admission-gate prototype on an emulated OCPP 2.0.1 stack.

Package layout
--------------
common.py        canonical JSON, time, logging, TLS contexts, work-directory layout
pki.py           test PKI (root CA, leaf certificates, OCSP responder certificate)
sigenv.py        signed request envelope: sign, hash, verify origin
ocsp.py          OCSP request/response helpers, responder process, status checker
contract.py      common contract: allow = baseline AND bound AND pi (Eq. 2)
policy_a1.py     pi_1 terms for DSO ingress (Table S14 records A1-*)
policy_a2.py     pi_2 terms for EMS admission (Table S14 records A2-*)
grant.py         grant issued by the Policy Administrator; pre-authorization records
dispatch_pep.py  enforcement point immediately before OCPP transmission (fan-out binding)
pe_service.py    Policy Engine / Policy Administrator process
csms.py          CSMS process: OCPP 2.0.1 server, DSO ingress API, ingress PEP, translator
composer.py      station-side charging-limit composer
station.py       charging-station emulator process: OCPP client, EMS intake, A2 PEP
relay.py         TLS-terminating relay with fault injection
clients.py       DSO and EMS clients
proc.py          process orchestration for the experiments
"""

__version__ = "0.1.0"
