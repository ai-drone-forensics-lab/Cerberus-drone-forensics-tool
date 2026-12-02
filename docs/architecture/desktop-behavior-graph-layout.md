# Behavior graph overview

- Aircraft, Android, and iOS use equal observation lanes. Each lane shows up to twelve types in a four-column, three-row grid without increasing the graph's canvas height. Source nodes show the number of represented types.
- With more than twelve types, the first eleven remain individual nodes and the twelfth opens all remaining representative observations. Exactly twelve types are all individually visible. Hovering reveals the full label; clicking opens the existing evidence inspector and original/timeline navigation.
- Empty sources show one connection or observation status, rather than unused placeholder nodes. A missing or pending connection still refers to the selected flight and does not imply absence of all records from that platform.
- This is an overview of the existing engine-backed selection: up to eighteen representative observations per linked session, grouped by displayed type. It does not claim to enumerate every event in the case or alter engine connection judgments. The observation inspector remains available for detailed browsing.
- Default zoom retains the complete graph within the viewport. Explicit zoom still supports detailed inspection.

Run the Desktop smoke executable with `--verify-behavior-graph-layout <synthetic-schema-9-manifest>`, using the fixtures generated for assessment verification. The test modifies only a separate Analysis database copy, renders 0, 1, 12, and 18 types for each source at 1080×720 and 800×540, checks all graph nodes for overlap and viewport overflow, exercises the iOS overflow inspector, and captures screenshots. The original Analysis database hash must remain unchanged.
