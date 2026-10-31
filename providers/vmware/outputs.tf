# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

output "addresses" {
  value       = { for key, n in var.nodes : key => n.nics[0].address }
  description = "Management address per node"
}
