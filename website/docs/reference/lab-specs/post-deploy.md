---
sidebar_position: 7
---

# Post-deploy playbooks

`post_deploy` lists playbook paths relative to the spec file.
`olab up` checks that each exists before it creates anything.
After the olab deployment finishes, it runs each playbook in order against the same inventory.
Each run gets the generated secrets and `olab_endpoints_file`, the path of the deployment's `endpoints.json`.
With the wrapper, keep the playbooks below the directory you run olab from.
A playbook reads the lab's addresses from that file, see [`olab endpoints`](../commands/endpoints.md#the-endpoints-file).
