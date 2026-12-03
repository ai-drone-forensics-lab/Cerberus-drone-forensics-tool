# Analysis-only Desktop inspection

Selecting an Analysis database opens its latest completed run without discovering or requiring a Common database. The reader verifies the Analysis hash, supported schema, run status, engine version, and stored row counts. The stored Common hash remains provenance metadata; it is not a requirement to locate that file.

External JSON manifests may optionally connect a Common database. A missing Common path disables original tracing rather than blocking result inspection. If the declared Common file exists, its hash must still match the Analysis run. Completed-case validation and newly generated case validation retain their strict Common checks.

Dashboard summaries, timeline facts, observations, and behavior links use stored Analysis data. Track coordinates and heights are scoped to the selected Analysis run and stored basis tags. When Common is connected, the existing source-run provenance check remains active. Without Common, no source file path or locator is invented; original navigation is disabled while the source-record identifier remains inspectable.

`--verify-standalone-analysis <analysis.sqlite3>` in the Desktop smoke executable checks the acquired HOVER file without Common, stored track values, missing and mismatched optional Common paths, Analysis hash rejection, native WPF views, and unchanged Analysis bytes. Existing schema 5–9 assessment checks verify that connected Common/Evidence origin resolution still works.
