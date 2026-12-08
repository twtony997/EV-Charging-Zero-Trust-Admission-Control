# Codebook: evidence category and applicability of provisions in standards

Version 0.4, fixed before coding began. The coders worked with the Korean original of this document; this is its English rendering. It differs from the original in three places, none of which changes a rule, a code list or the order of judgment: the field that the coders' version calls `Q` is called **source check** here and in the public coding sheets; the definition of code C in 4.7 reads "the applicable conditions (those marked Y under p, s or f)" where the original reads "the conditions of p, s and f"; and Annexes A and B were added as reference material.

The first draft of this codebook was written with the assistance of an AI tool from the category definitions of the manuscript; the first author reviewed and finalized it. All coding decisions were made without AI tools.

## 1. What is coded

Each provision of a standard is read on its own, and fixed codes record **to whom, about what, under which conditions and how strongly** it applies, and **what kind of evidence it provides about the security of a communication relation**.

- One row is one provision. Ten fields are filled per row (eleven on sheet B).
- The basis of every judgment is the **text of the provision in the document**. The coders' sheets carried an excerpt that served only to locate the provision and could be cut short. Where the document and the excerpt differ, the document prevails. The public sheets do not carry the excerpt.
- Knowledge from outside the provision (how products implement it, what another standard says) is not used. Only what the provision states counts.
- No field is left empty for lack of certainty. The closest code is chosen and the reason for the hesitation is written in the memo field. These memos are one of the results of the exercise.

## 2. Unit of coding

| Document | One row |
|---|---|
| OCPP 2.0.1 Part 2 | One row of a requirements table: identifier, precondition, requirement definition and note are read together. |
| ISO 15118-20 | One requirement carrying a `[V2G20-number]` tag. |
| NIST IR 8473 | **One domain cell** of one subcategory in a profile table (for example `AM-1 | EV`). The other domain cells of the same subcategory are not considered. |
| ENISA Smart Cars | One security measure (for example `TM-08`). |
| IEC 62443-3-3 | The base requirement of one system requirement (SR). Requirement enhancements are not considered. |
| Sheet B | The clause or requirement indicated. Where a whole clause is one row, the whole body of the clause is considered. |

## 3. Entities

The terms of a provision are translated into the ten entities and two general codes below.

| Code | Entity | Includes |
|---|---|---|
| EVI | Vehicle internals | ECUs, BMS, CAN bus, sensors, telematics unit, head unit and other components inside the vehicle |
| EVCC | Vehicle communication controller | The EVCC of ISO 15118. "EV" used as a communication partner is the EVCC |
| SECC | Supply equipment communication controller | The SECC of ISO 15118 |
| CS | Charging station | The Charging Station of OCPP, the EVSE itself (connector, meter, HMI, station firmware) |
| CSI | Station-internal equipment | Cooling, power modules, built-in energy storage system (ESS), safety devices: equipment inside the station that is not an OCPP endpoint |
| CSMS | Charging station management system | CSMS, back end of the charging station operator, Local Controller |
| EMSP | eMSP and external services | eMSP, manufacturer back end, OTA server, mobile application, contract certificate services |
| UTIL | Grid side | Utility, DSO, DER, building or site EMS, SCADA |
| PKI | Trust infrastructure | Root and subordinate CAs, OCSP responder, CRL distribution point |
| WL | Wireless access | WLAN access point, RADIUS, cellular access network |
| ORG | Organization | Policies, procedures, training and plans carried out by an organization such as a manufacturer or operator; not a function of a particular device |
| GEN | General | A subject that does not denote a particular entity, such as "the control system" or "each V2G entity" |

Where "V2G entity" clearly means both the EVCC and the SECC, r1 = EVCC and r2 = SECC (ordering rule of 4.3).

## 4. Fields

The order of judgment is: source check → m → r1, r2 → o → h → p, s, f → (sheet B only: a) → E. The fields are filled in this order.

### 4.1 Source check

| Code | Meaning |
|---|---|
| V | The provision was found in the stated edition and location, and its wording equals the excerpt. An excerpt that is cut short or followed by other text counts as equal. |
| D | The provision was found, but its wording differs from the excerpt. The difference is noted in the memo. The other fields are filled from the document. |
| N | The identifier or clause was not found in the stated edition. The other fields are left empty. |

Sheet B has no excerpt: V if the provision was found, N if not.

### 4.2 m: normative strength

The **main requirement sentence** of the provision is considered. For OCPP this is the sentence in the requirement-definition cell; the note is not considered.

| Code | Wording in the document |
|---|---|
| S | shall, shall not, must, must not, required |
| R | should, should not, recommended, not recommended, "should consider" |
| M | may, optional, can (in the permissive sense), "may consider", "might consider" |
| G | A guidance statement without one of these auxiliaries, written as an imperative or a noun phrase (for example "Protect the integrity of …") |
| N | No requirement or recommendation (for example "Applicable, but no additional … considerations.", or a sentence that only defines or explains) |

Where there are two or more main sentences of different strength, the strongest is recorded and the memo notes it (S > R > M > G > N).

If m = N, then r1 = ORG, r2 = NONE, o = OTH, h = C, p = s = f = N, and only E is judged, according to 4.8.

### 4.3 r1 and r2: acting entity and counterpart

- **r1** is the entity that **has to carry out** the control required by the provision: one of the twelve codes of Section 3.
- **r2** is the **counterpart** towards which the control is directed: one of the ten entities of Section 3, or ANY (an unspecified external counterpart: "all external connections"), or NONE (no counterpart: a control that ends within the acting entity).

Rules

1. Even where the grammatical subject is the owner or manufacturer of a device, r1 is the device if what is required is a **technical control implemented in that device**. Example: "EVSE owners/operators should consider encrypting all traffic leaving the EVSE" → r1 = CS.
2. Where what is required is an **activity of an organization**, such as a policy, a procedure, training, an asset inventory or a plan, r1 = ORG.
3. Where the same is required of two entities ("The Charging Station and CSMS SHALL …"), the one that comes first in the following order is r1 and the other is r2: EVI, EVCC, SECC, CS, CSI, CSMS, EMSP, UTIL, PKI, WL.
4. Where the counterpart is not named in the provision but the table or clause to which the provision belongs clearly deals with the communication of one pair only, that counterpart is recorded (for example a TLS requirement in a security-profile table of OCPP → the counterpart is the CSMS or the CS).
5. Where the counterpart cannot be determined in this way, r2 = NONE. A counterpart is not supplied by guessing.

### 4.4 o: object

The list of codes below (CRED to OTH) was defined when this codebook was written, so that the object o of the conditional relation in Section 4.2 of the manuscript can be coded.

**What the control deals with.** One code is chosen.

| Code | Object | Examples |
|---|---|---|
| CRED | Certificates, keys, passwords and their life cycle | Issuance, renewal, revocation, storage, key length, certificate fields |
| ACC | Accounts and access rights | Identification and authentication of users and processes, authorization, limits on login attempts |
| CHAN | Communication channel and session | Connection establishment, mutual authentication procedure, TLS version, cipher suites, encryption in transit |
| MSG | Application messages, commands, transmitted data items | Message format and sequence, acceptance or rejection of a command, signed meter values |
| DATA | Stored data and personal data | Encryption at rest, protection of personal data, deletion of data |
| FW | Firmware and software | Update, signature verification, integrity check |
| CONF | Settings and configuration | Security-profile setting, configuration variables, default values |
| LOG | Logs, events, detection | Recording and notification of security events, monitoring |
| AVL | Availability and recovery | Resource management, handling of denial of service, backup, recovery |
| PHYS | Physical devices and physical access | Physical interfaces, tamper protection, physical access control |
| PROC | Organizational procedures | Policy, roles and responsibilities, training, supply-chain management, incident response plan |
| OTH | None of the above | The memo states what it is |

Where two or more apply, the object **directly handled by the main verb** is chosen. If that does not decide it, the code higher in the table is chosen.

- "A password is stored in a configuration variable" → CRED (what is handled is the password).
- "A security event is reported to the CSMS in a message" → LOG (what is handled is the security event).
- "The connection uses TLS" → CHAN. "This message carries a signature" → MSG.

### 4.5 h: hop

| Code | Meaning |
|---|---|
| S | Single entity. The control ends within r1 (r2 = NONE): storage, internal verification, internal setting. |
| D | Direct. A control on the segment over which r1 and r2 communicate directly with each other. |
| M | Mediated. The provision deals with the flow between r1 and r2 but states that another entity relays it or acts on behalf of one of them. The relaying entity is noted in the memo. |
| C | Common. An organizational or system-wide requirement not bound to a particular segment (r1 is ORG or GEN). |

h is nearly determined by r1 and r2.

- If r1 is ORG or GEN, h = C, even where an entity was recorded as r2.
- If r1 is an entity and r2 = NONE, h = S.
- If r1 is an entity and r2 is an entity or ANY, h is D or M. Only this choice requires judgment.

### 4.6 p, s, f: conditions of application

Each is Y or N.

| Field | Y is recorded where |
|---|---|
| p, profile condition | The provision applies only under a **named security profile, security level or selected option**, including the case where it stands in a table or clause reserved for such a profile. Example: a row of the requirements table of an OCPP security profile. |
| s, state condition | The provision applies only in a **particular state, on a particular event or under a precondition**: "If …", "When …", "Upon receipt of …", or a non-empty precondition cell in OCPP. |
| f, feature or medium condition | The provision applies only to an **optional feature or a particular medium**. Examples: WLAN, Plug & Charge, bidirectional power transfer, Local Controller, a station that supports ISO 15118. |

N is recorded where there is no condition or the provision always applies. Where Y is recorded, the memo states the condition in a phrase.

### 4.7 a: relation to the reference boundary (sheet B only)

Each row of sheet B names a reference boundary. The field records whether the **relation addressed by the provision** (r1, r2, o, h and the conditions) is the relation of that boundary.

| Code | Meaning |
|---|---|
| Y | The same. The acting entity, the counterpart and the object of the provision are those judged at the boundary. |
| C | Conditionally the same: only when the applicable conditions (those marked Y under p, s or f) are met. The memo states the condition. |
| N | Different. The provision deals with another segment, another acting entity or another object. |

On sheet B, too, r1 to f are filled for **the provision itself**. They are not adjusted to the boundary.

### 4.8 E: evidence category

One of four codes records what kind of evidence the provision provides about the security of a communication relation. The questions below are asked in order.

**A provision with m = N is decided without the questions.** If it points to a standard or control catalogue outside the five documents and only states that it applies, E = X. If it only explains or defines, without such a pointer, E = R.

**Question 1. Does the provision require or recommend a security control?**
A security control makes one of the following happen: authentication, checking of authorization, protection of confidentiality, protection of integrity, maintenance of availability, security logging and detection, revocation or status checking of certificates, security updates, recovery from failure or attack, and the management procedures for these.

- No → **R**. The provision only establishes or describes a relation or a function (address assignment, message sequence, timers, description of a topology).
- Yes → question 2.

**Question 2. Does this provision state what has to be done?**

- No. The provision only points to a standard, regulation or control catalogue outside the five documents, and without it one cannot tell what has to be done → **X**.
- Yes → question 3.

Where what has to be done is stated in the provision and another document settles only the **details of the method**, E is not X. Example: "TLS SHALL be implemented as in [RFC] …" states the requirement to implement TLS, so the judgment continues with question 3.

**Question 3. Does the control apply directly to the interaction between two specified entities?**

- Yes → **D**. Both conditions must hold: r2 is one of the ten entities of Section 3 (not ANY), and the object of the control is the connection between r1 and r2, their mutual authentication, or the messages or data exchanged between them (h = D).
- No → **I**. One of the following holds.
  - The control is a capability, storage, processing or setting within one entity (h = S).
  - The counterpart is not specified (r2 = ANY). A control on all communication of an entity, such as "all external communication", is treated as a capability required of that entity, because the provision does not say for which pair it is required.
  - The provision deals with one segment of a mediated flow only (h = M).
  - The requirement is organizational or system-wide (h = C).

| Code | Name | Definition in one line |
|---|---|---|
| D | Direct obligation or recommendation | Requires or recommends a security control directly on the interaction between two specified entities. |
| I | Prerequisite or constituent-hop control | Places a security control on one entity or one segment, which by itself is not a requirement on the relation of a pair as a whole. A control without a specified counterpart belongs here. |
| X | External-source control | Points to a control whose content lies outside the five documents. |
| R | Relationship recognition | Establishes or describes a relation, role, function or topology without placing a security control. |

**E on sheet B.** The same questions are asked about **what is judged at the reference boundary**.

- D: the provision directly requires or recommends something about the judgment made at that boundary (for example who is authorized to perform that action on that object).
- I: the provision places a security control on a segment of the flow connected to the boundary, or on a prerequisite, without settling the judgment made at the boundary.
- X: the provision points outside the five documents for the control of that boundary.
- R: the provision only recognizes or describes the relation or topology of that boundary.
- Where the coder judges that the provision is unrelated to the boundary, E is left empty and the memo says "unrelated".

### 4.9 Not recorded separately

The state of source verification is not recorded as a separate category: it is covered by the source check of 4.1. The edition (e) is already given in the sheets.

## 5. Examples

The provisions below were removed from the sampling frame before the sample was drawn. They are not in the sample. The entries describe the provisions in the authors' words; the wording is to be read in each document.

### 5.1 Sheet A

| Provision | What it is about | Source check | m | r1 | r2 | o | h | p | s | f | E | Reason |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| OCPP A00.FR.401 | The station authenticates itself to the CSMS with its station certificate | V | S | CS | CSMS | CHAN | D | Y | N | N | D | Row of the table for profile 3. Directly requires authentication of the connection between two entities. |
| OCPP A00.FR.317 | TLS is implemented as in the referenced documents, without modification | V | S | CS | CSMS | CHAN | D | Y | N | N | D | What has to be done (implement TLS) is in the provision, so not X. Required of both ends alike, so r1 = CS by the ordering rule. |
| OCPP A00.FR.205 | The password is stored in a configuration variable and has sufficient entropy | V | S | CS | NONE | CRED | S | Y | N | N | I | A rule on storage and generation inside the station. |
| OCPP L01.FR.12 | The station verifies the digital signature of the file with the firmware signing certificate | V | S | CS | NONE | FW | S | N | N | N | I | Verification inside the station. |
| OCPP A04.FR.01 | The station notifies the CSMS of a critical security event | V | S | CS | CSMS | LOG | D | N | Y | N | D | There is a "When …" condition. What is handled is the security event. |
| ISO V2G20-1235 | Mandatory use of TLS by both ends under the -20 protocol namespace | V | S | EVCC | SECC | CHAN | D | N | Y | N | D | There is an "if …" condition. |
| ISO V2G20-016 | Handling of IP address assignment by the EVCC | V | S | EVCC | NONE | CHAN | S | N | N | N | R | A connectivity function, not a security control. |
| NIST DS-2 \| XFC/EVSE | Owners and operators should consider encrypting all traffic leaving the EVSE | V | R | CS | ANY | CHAN | D | N | N | N | I | The subject is the operator, but the control is implemented in the device (4.3, rule 1). The counterpart is not specified, hence I (4.8, question 3). |
| NIST AM-2 \| EV | Manufacturers should consider providing software updates and patches regularly to owners and third parties | V | R | ORG | NONE | FW | C | N | N | N | I | An activity of an organization (4.3, rule 2). |
| NIST CO-3 \| EV | Applicable, without considerations specific to the EV; a control catalogue is cited | V | N | ORG | NONE | OTH | C | N | N | N | X | No requirement content, and a pointer to an outside control catalogue: rule for m = N (4.2). |
| ENISA TM-08 | Protect the integrity and authenticity of all external communication between the vehicle and its counterparts | V | G | EVI | ANY | CHAN | D | N | N | N | I | An imperative without an auxiliary. The counterpart is not specified, hence I (4.8, question 3). |
| ENISA OP-01 | Encourage the sharing of security information among stakeholders | V | G | ORG | NONE | PROC | C | N | N | N | I | An organizational procedure. |
| IEC SR 1.1 | System-wide capability to identify and authenticate human users | V | S | GEN | NONE | ACC | C | N | N | N | I | A capability required of the system as a whole. |

### 5.2 Sheet B

| Provision | Boundary | Source check | m | r1 | r2 | o | h | p | s | f | a | E | Reason |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| OCPP Part 2 A00.FR.401 | A1 | V | S | CS | CSMS | CHAN | D | Y | N | N | N | I | The provision deals with the segment between station and CSMS. Acting entity and segment differ from what is judged at A1 (the authority of the requesting party). It protects one segment of the flow that the command passes. |
| OCPP Part 1 8.2 (Local Proxy) | A4 | V | N | ORG | NONE | OTH | C | N | N | N | Y | R | Describes a configuration in which a relaying device connects station and CSMS. The relation is that of A4, but no security control is placed. Rule for m = N. |

## 6. Cases that are easily confused

1. **A condition appears only in the note.** The note is not used for m or s. Only the main requirement sentence and the precondition are considered.
2. **"Same as A00.FR.xxx".** The provision referred to is not looked up. The sentence of the present row is judged.
3. **A provision gives only the number of another provision as its precondition.** s = Y. Only the fact that a precondition exists is considered.
4. **The sentence does not state a security purpose, but the provision stands in a security clause.** Question 1 is judged on the sentence of the provision. It is "yes" if the act required by the sentence is in the list of security controls. A clause heading alone does not make it "yes".
5. **A functional requirement that is part of a security function** (for example a field rule for a certificate installation message). If only the format or sequence of messages is fixed, E = R; if verification, rejection or protection is required, E is D or I.
6. **One provision requires two controls.** o and E follow the first control of the main requirement sentence; the memo notes the second.
7. **Communication is to be protected, but the counterpart is not stated.** r2 = ANY and h = D are recorded, and E = I. Even with h = D, E is not D unless the counterpart is specified.

## 7. What a coder does not do

- Look at another person's coding, the manuscript of the paper or the data files of the repository.
- Put a provision into an AI tool to obtain codes. The exercise measures human judgment.
- Change earlier rows in bulk afterwards. A coder who realizes that a rule was misunderstood notes the time and the content in the memo field or a separate note and informs the authors.

## Annex A. Reference boundaries of sheet B

Reference material added to the public version; it is not part of the codebook text that the coders used. The coders had these descriptions in sheet B itself, in the column that names the reference boundary of each row. They are rendered here from that column.

| Boundary | Description | What is judged |
|---|---|---|
| A1 | The point at which it is decided whether to accept a load or power control request that a DSO (the provider of grid signals) has sent to the CSMS over an interface other than OCPP, before the CSMS turns it into an OCPP command. | Whether the requesting party is authorized for that group of charging stations and for that action. |
| A2 | The point at which it is decided whether to accept an external limit or constraint that an on-site EMS (site or building controller) gives to the charging-station side, before it enters the composition of charging limits. | Whether that EMS is authorized to add, change or withdraw that constraint for that site and target. |
| A4 | The point at which admission and session protection are decided when a charging station establishes and maintains an OCPP session with the CSMS through an access network. | Whether the device and the session keep the approved security profile, the TLS conditions and the certificate status. |

## Annex B. Code table

Reference material added to the public version; it is not part of the codebook text that the coders used. The coders had a table of this kind as a tab of their coding sheets. The wording below follows the body of this codebook.

| Field | Codes | Meaning |
|---|---|---|
| source check | V / D / N | V found and wording equal · D found, wording differs from the excerpt · N not found (remaining fields empty) (sheet B: V if found, N otherwise) |
| m | S / R / M / G / N | S shall, must · R should, recommended · M may, optional, can · G guidance without auxiliary · N no normative content |
| r1 | EVI / EVCC / SECC / CS / CSI / CSMS / EMSP / UTIL / PKI / WL / ORG / GEN | Entity that has to carry out the control. ORG organization, GEN no particular entity |
| r2 | EVI / EVCC / SECC / CS / CSI / CSMS / EMSP / UTIL / PKI / WL / ANY / NONE | Counterpart. ANY unspecified external counterpart, NONE no counterpart |
| o | CRED / ACC / CHAN / MSG / DATA / FW / CONF / LOG / AVL / PHYS / PROC / OTH | Credentials · accounts and access rights · channel and session · messages and commands · stored data · firmware · settings · logs and detection · availability and recovery · physical · organizational procedures · other |
| h | S / D / M / C | S single entity · D direct · M mediated · C common |
| p | Y / N | Applies only under a named security profile, security level or selected option |
| s | Y / N | Applies only in a particular state, on an event or under a precondition |
| f | Y / N | Applies only to an optional feature or a particular medium |
| a (sheet B only) | Y / C / N | The relation addressed by the provision is, with respect to the reference boundary: Y the same · C conditionally the same · N different |
| E | D / I / X / R | D direct obligation or recommendation · I prerequisite or constituent-hop control · X external-source control · R relationship recognition only |
