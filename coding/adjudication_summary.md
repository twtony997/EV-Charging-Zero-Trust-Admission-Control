# Reconciliation of the two codings: summary

Two authors coded 110 sampled corpus items (sheet A) and 16 clause–boundary pairs (sheet B) independently, with the codebook (version 0.4), without AI tools and without comparing codes while coding. Coder 1 is the first author, who had produced the original mapping; coder 2 is the second author, who had not taken part in it. Agreement was computed on the codes as first given (`agreement/agreement_summary.csv`) and was not recomputed after reconciliation.

## What had to be reconciled

| | Sheet A | Sheet B | Total |
|---|---|---|---|
| Provisions coded | 110 | 16 | 126 |
| Cells in which the coders differed | 112 | 27 | 139 |
| Provisions with at least one such cell | | | 80 |

Disagreeing cells by field: object 28, evidence category 27 (sheet A 21, sheet B 6), state condition 20 (15, 5), hop 16, feature or medium condition 15 (10, 5), counterpart 13, relation to the boundary 8 (sheet B only), acting entity 7, normative strength 3 (2, 1), profile condition 2 (sheet B). The coders did not differ on the source check.

## How it was done

1. The disagreeing cells were grouped by field and by the two codes given (51 groups, `adjudication_groups.csv`).
2. For each group the two coders discussed how the rule of the codebook is to be read and wrote down the reading they agreed on.
3. For each provision they then decided the final code against the document, applying the agreed reading.
4. Cells on which they did not agree were decided by the third author.
5. The final codes were checked against the mechanical rules of the codebook. No row breaks a rule.

## Outcome

| | Cells |
|---|---|
| Resolved by discussion between the two coders | 135 |
| Decided by the third author | 4 |
| Final code equals the code of coder 1 | 93 (sheet A 69 of 112, sheet B 24 of 27) |
| Final code equals the code of coder 2 | 42 |
| Final code equals neither | 4 |

The four cells decided by the third author concern three provisions: the object of two provisions (final code OTH in both) and the counterpart and hop of one OCPP provision on a Local Controller (final codes CSMS and D).

After reconciliation the evidence categories are D 14, I 48, R 48 on sheet A and D 5, I 4, R 7 on sheet B. No provision has the category X after reconciliation.

## Readings agreed for the larger groups

The coders' own wording (in Korean) is in `adjudication_groups.csv`; the reason for each cell is in `adjudication_record.csv`. In English:

- **State condition (sheet A, 13 items).** Y where the main requirement applies only on a particular event, in a particular state or at a particular point of a procedure. N for a standing rule that only restricts the role or an attribute of the acting entity or fixes a reference value.
- **Counterpart (9 items).** SECC where the provision covers both ends or concerns the direct connection, session or channel. NONE where the control ends within one entity, such as a local port capability or internal processing.
- **Evidence category, R against I (8 items).** R where the provision only fixes a format, a field, the scope of a calculation or a general operating relation. I where it puts forward a security control such as logging, detection or fail-safe behaviour, even in optional wording.
- **Hop (7 items).** S if there is no counterpart; D where a direct session with a specific counterpart is handled.
- **Feature or medium condition (7 items).** Y for a requirement of an optional feature or of a clause limited to a particular medium. N where only a deployment environment or a state condition already recorded is involved.
- **Object, MSG against FW (5 items).** MSG where the main verb directly handles the sending of, or the response to, a message; firmware is then the context and not the object.
- **Evidence category, R against D (5 items).** R where only the format or order of a certificate request, of message fields or of a follow-up response is fixed and no verification or protection is required.
- **Evidence category for NIST IR 8473, R against X (5 items).** Only the one domain cell is coded. A reference column outside the cell is no ground for X; a cell that only describes examples is R.
- **Sheet B, relation to the boundary (7 pairs).** The relation is that of boundary A4, but each provision applies only when its profile or state condition is met: C (conditionally the same).
- **Sheet B, state condition (5 pairs).** Y where a condition such as overlapping profiles or a variable that permits a downgrade is stated; N for a definition of purpose or a standing rule of composition.
- **Sheet B, feature condition (5 pairs).** Y: parallel control by an on-site EMS and the Smart Charging clauses are limited to an optional feature.
- **Sheet B, evidence category (4 pairs).** R: rules on the purpose of charging profiles, the composition of limits and the use of fields place no control on the authority of the EMS that is judged at boundary A2.

## Consensus codes and the original mapping

The reconciled codes of sheet A imply a placement for each item. The placement type equals that of the original mapping for 65 of the 110 items, and the acting entity is among the entities of the original placement for 77 (`agreement/consensus_vs_original_placement.csv`). Twenty items that the original mapping had placed on one entity are assigned to a pair of entities by the reconciled codes; six of them are direct evidence (D) and fourteen recognize a relation only (R). The first author reviewed the six and found that none provides evidence for an objective that the original mapping had judged to be without evidence. The original placements were not redone.
