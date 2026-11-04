# Dashboards

These dashboards are copied from `bootstrap/roles/grafana/files/provisioning/dashboards/` in the OpenNMS benchmark repository (https://github.com/indigo423/opennms-benchmark), commit `cb9385436c4110871aa0ebe92c5295f71834e634` on `main`.
That repository is Apache-2.0, like olab.

- `node-exporter.json`
- `prometheus-jvm_rev1.json`
- `pyroscope-profiles.json`
- `onms-minion-internal.json`
- `prometheus-core-internals_rev9.json`
- `victoriametrics-single-node_rev58.json`

One change: `prometheus-jvm_rev1.json` has four field overrides that match series from one benchmark host by address.
That address is now `192.0.2.4:9111`, because `make check-identifiers` allows only documentation addresses.
The overrides match nothing in an olab lab either way.

They pick their datasource through type-based template variables, so they need no uid changes.
The `app="core"` and `app="minion"` label filters match the benchmark's `jmx` scrape job.

`ansible/roles/olab_gateway/files/sshd-custom.conf` comes from `bootstrap/roles/common/files/etc/ssh/sshd_config.d/custom.conf` at the same commit.
