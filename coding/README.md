# Coding exercise: public records

Records of the independent coding of provisions reported in the article. Two authors coded 110 sampled corpus items (sheet A) and the 16 clause–boundary pairs cited by the policy records (sheet B) with a written codebook.

| File | Content |
|---|---|
| `codebook_v0.4_en.md` | The codebook, version 0.4, in English. The coders used the Korean original. |
| `sample_list.csv` | What was coded: document and edition, item, location and, for sheet B, the reference boundary. |
| `coding_sheet_coder1.csv`, `coding_sheet_coder2.csv` | The codes of each coder as first given, with the coder's memos (in Korean, as written). Coder 1 is the first author, coder 2 the second author. |
| `agreement/agreement_summary.csv` | Agreement, Cohen's kappa and a bootstrap interval per field, before reconciliation. |
| `agreement/agreement_by_source.csv` | Agreement and kappa per source document (sheet A). |
| `agreement/confusion_<sheet>_<field>.csv` | Confusion matrix of the two coders for each field. |
| `adjudication_record.csv` | Every cell in which the coders differed: both codes, final code, who resolved it, reason (in Korean, as written). |
| `adjudication_groups.csv` | The disagreements grouped by field and direction, with the reading agreed for each group (in Korean, as written). Items noted as unresolved are those the group's reading did not settle; the coders then decided them by discussion (`resolved_by` in `adjudication_record.csv`). |
| `adjudication_summary.md` | Summary of the reconciliation in English. |
| `consensus_codes.csv` | The codes after reconciliation. |
| `agreement/consensus_vs_original_placement.csv` | Placement implied by the reconciled codes against the placement of the original mapping (sheet A). |
| `../corpus/corpus_changes.csv` | Items placed anew and items added to the corpus after the coding exercise, with reasons. |

Notes

- The sheets used by the coders carried an excerpt of each provision for locating it. The excerpt is not part of these files; the provisions are to be read in the documents at the locations given.
- The field that the coders' sheets call `Q` is called `source_check` here.
- Field `a` exists on sheet B only. Empty cells in that column on sheet A are not missing values.
- Agreement refers to the codes as first given. It was not recomputed after reconciliation.
- The sample is a disproportionate stratified sample (ISO 15118-20 47, OCPP 24, ENISA 15, NIST IR 8473 12, IEC 62443-3-3 12).
