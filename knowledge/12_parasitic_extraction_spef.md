# Parasitic Extraction (SPEF) and OpenSTA Accuracy
After detailed routing, OpenRCX extracts wire resistance and capacitance into `6_final.spef`.
When querying OpenSTA on `6_final.odb`, always call `read_spef` after `read_db` and `read_sdc`; omitting SPEF underestimates wire delay and makes slack appear artificially optimistic.
