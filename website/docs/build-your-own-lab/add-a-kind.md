---
sidebar_position: 6
---

# Add a component kind

Add a kind when a lab needs software that no [kind](../reference/lab-specs/components.md#kinds) installs.
A kind maps a `kind:` value in a spec to an Ansible role and a play.
This is a change to olab itself, so it goes through a pull request as [CONTRIBUTING.md](https://code.no42.org/no42/olab/src/branch/main/CONTRIBUTING.md) describes.

The steps use a kind named `loki` with the role `example.logs.loki` as the example.
The kind, the role and its variables are made up.

## Before you start

- An issue describes the kind.
- `make setup` has run in your checkout.
- An Ansible role installs the software on Ubuntu 26.04 and takes the version from one variable.
- The role is released in a collection.
  Of the component roles, only those for the monitoring VM and the gateway live in `ansible/roles/`.

## 1. Pin the collection

Skip this step when the role ships in a collection that `ansible/requirements.yml` already pins.

Add the collection to `ansible/requirements.yml`.
Pin a git collection to the commit SHA of a release tag, with the tag in the trailing comment:

```yaml
  - name: https://example.com/logs/ansible-logs.git
    type: git
    version: 0123456789abcdef0123456789abcdef01234567  # v1.2.0
```

Renovate updates such a pin only for a repository on github.com.
A collection on another host needs its own entry in `customManagers` in `renovate.json`.

Pin a Galaxy collection to one exact version.
The install runs with `--no-deps`, so pin every collection the new one depends on as well.

Install the collections:

```sh
make collections
```

## 2. Register the kind

Add an entry to `KINDS` in `olab/kinds.py`:

```python
    "loki": Kind(
        name="loki",
        group="loki",
        role="example.logs.loki",
        version_var="loki_version",
        providers=VM_PROVIDERS,
        ports={"http": 3100},
        default_disk_gb=50,
        max_count=1,
    ),
```

| Field | Required | Default | Meaning |
| --- | --- | --- | --- |
| `name` | yes | | The `kind:` value in a spec. Same as the key in `KINDS`. |
| `group` | on a VM provider | | The inventory group the VMs join. The play in step 3 targets it. |
| `role` | on a VM provider | | The role the play runs, as `<namespace>.<collection>.<role>`. |
| `version_var` | on a VM provider | | The role variable that receives the component's `version`. |
| `ports` | no | none | Named ports of the service. The endpoints file lists them, and wiring builds a peer's `address:port` from them. |
| `routed_cidr_var` | no | none | The role variable that holds a network the component routes, such as the simulated devices of `nl6`. |
| `routed_cidr_default` | no | none | That network when the spec does not set the variable. A route `via` the component uses it as its default `to`. |
| `default_disk_gb` | no | `20` | The root disk in GiB when the spec sets no `resources.disk`. |
| `max_count` | no | no limit | The highest `count` a spec may set. `olab validate` rejects a higher one. |
| `instead` | no | none | The kind that brings the same software to the providers this kind is not on. A provider that refuses the kind names it. |
| `providers` | yes | | The providers that run the kind: `VM_PROVIDERS`, or `PROVIDERS` for a kind that also runs on compose. Any other provider refuses a spec with the kind. A kind on compose also needs a recipe in `_RECIPES` in `olab/compose.py`. |

A component joins only the networks in `SEGMENTS`, in the same file.
A kind that needs a network of its own also needs a new entry there, in `olab/schema/spec-v2.json` and in the [networks reference](../reference/lab-specs/networks.md).

Three tests now fail, and steps 3 and 5 fix them:

```sh
uv run pytest tests/test_site_kinds.py tests/test_docs.py -q
```

Expected output:

```text
FAILED tests/test_site_kinds.py::test_every_kind_has_a_play[loki] - Assertion...
FAILED tests/test_docs.py::test_kinds_table_states_the_default_disk - Asserti...
FAILED tests/test_docs.py::test_components_page_lists_every_kind - AssertionE...
3 failed, 76 passed in 1.39s
```

## 3. Add the play

Add a play to `ansible/site.yml` that targets the group and runs the role:

```yaml
- name: Deploy Loki
  hosts: loki
  gather_facts: true
  become: true
  roles:
    - example.logs.loki
```

Plays run in file order.
Put the play after every component the new one connects to at install time, and before every component that connects to it.
The Sentinel play follows the Core play for this reason, because the Core creates the database schema.

Add the group at the same position to the list in `test_play_order` in `tests/test_site_kinds.py`.

## 4. Wire it to its peers

Skip this step when the role needs no address of another component and no other component needs its address.
Every host already gets the `version_var` and the component's `vars` from the spec.

Wiring has two halves, in two modules.

1. Resolve the peer in `_resolve_peers` in `olab/spec.py`.
   `_one_peer` finds the one component of the given kinds on a shared network and returns its name and that network.
   Its last argument, `required`, decides what a missing peer means.
   With `True` a missing peer raises a `SpecError` with the component's location.
   With `False` it returns `None`.
   Two candidates raise a `SpecError` in both cases.
   Store the result under a role name in `peers`.

   An optional peer of the Core is one more row in the table the Core loop already walks:

   ```python
   for role, kinds, label in (
       ("broker", {"kafka"}, "kafka"),
       ("flows", {"elasticsearch"}, "elasticsearch"),
       ("timeseries", {"mimir", "victoriametrics"}, "metric store"),
       ("logs", {"loki"}, "loki"),
   ):
   ```

   A peer the new kind itself requires is one call:

   ```python
   for loki in (c for c in components.values() if c.kind.name == "loki"):
       loki.peers["database"] = _one_peer(components, loki, {"postgresql"}, "postgresql", True)
   ```

2. Turn the peer into role variables in `olab/wiring.py`.
   Write a function that returns the variables for one host, or extend the one of the kind that gets the address.
   `peer_address` gives the peer's address on the shared network, and `peer_endpoint` gives `address:port` with a port from the peer's `ports`:

   ```python
   if "logs" in comp.peers:
       out["opennms_loki_url"] = f"http://{peer_endpoint(spec, alloc, comp.peers['logs'], 'http')}"
   ```

   Register a new function under the kind's name in `_VARS`.
   A value from the spec's `vars` wins over the one olab sets, with no extra code.

Cover both halves with tests: the peer rules in `tests/test_spec.py` and the variables in `tests/test_wiring.py`.

A lab with a monitoring VM scrapes the JMX exporter of the kinds listed in `_JMX` in `olab/monitoring.py`.
Other scrape jobs are built in `prometheus_config` in the same file.

A kind with a web UI gets no URL through the lab's proxy from the steps above.
A proxied path needs an entry in `_URLS` in `olab/endpoints.py` and a Traefik route in both `traefik_dynamic` in `olab/monitoring.py` and `gateway_traefik` in `olab/gateway.py`.
`_nl6_route` is a route that both share.

## 5. Document the kind

Add one row to the Kinds table in `website/docs/reference/lab-specs/components.md`:

```markdown
| `loki` | `loki` | `example.logs.loki` | `loki_version` | 50 GiB | `http` 3100 |
```

State a `max_count` in the sentences below the table.
When you added wiring in step 4, add a bullet to the Wiring section of the same page with the variables olab sets and the errors a spec can run into.

## 6. Add a catalog spec

Skip this step when no ready-made lab uses the kind.

1. Write `catalog/<name>.yml`, with the file name matching the spec's `name`.
   [Catalog names](catalog.md#names) describes how to pick one.
2. Add its row to the table in `catalog/README.md`.
3. Add a section to the [catalog page](catalog.md) that names `catalog/<name>.yml`.

## 7. Verify

Run the guards from step 2 again:

```sh
uv run pytest tests/test_site_kinds.py tests/test_docs.py -q
```

Expected output, with your own counts:

```text
79 passed in 1.03s
```

Validate a spec that uses the kind with the CLI from your checkout:

```sh
mkdir -p scratch
cat > scratch/loki.yml <<'EOF'
olab: 2
name: loki-test
components:
  loki: {kind: loki, version: "3.6.0", resources: {cpu: 2, memory: 4Gi}}
EOF
uv run olab validate -f scratch/loki.yml
```

Expected output:

```text
loki-test: 1 nodes
```

Run the pull request gate:

```sh
make check
```

The tests create no VM, so they cannot tell whether the role installs anything.
Bring the spec up on a real host before you open the pull request.
The `olab` wrapper runs the container image, so build the image from your checkout first and select its tag:

```sh
make image
export OLAB_VERSION=$(git describe --tags --match 'v*' --always --dirty | sed 's/^v//')
olab up -f scratch/loki.yml
```

Check on the VM that the software runs and answers on its ports.
Then tear the lab down:

```sh
olab down loki-test
```

State in the pull request which provider you ran it on and what you checked.

## Related

- [Components](../reference/lab-specs/components.md) lists every kind and what olab wires.
- [Write a spec](write-a-spec.md) covers `vars` and post-deploy playbooks, which change one lab without a new kind.
- [Tune a component](write-a-spec.md#tune-a-component) shows a JVM setting and the Pollerd and Collectd thread pools.
