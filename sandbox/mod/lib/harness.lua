-- Kept so scenarios that require "__factorio-agent-lab__.lib.harness" keep working. The test kit now lives in
-- its own mod (workbench/harness/), which the runner enables in every test instance. New tests should require
-- "__agent-lab-harness__.harness" directly. Only ever loaded under --test-arg test.
return require("__agent-lab-harness__.harness")
