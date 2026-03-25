# Kubernetes Node Capacity Analyzer

CLI tool for analyzing Kubernetes node-level resource allocation and capacity planning. Shows CPU/memory requests vs allocatable resources per node, identifies overcommitted nodes, and provides capacity planning recommendations.

## Features

- **🔍 Cluster-Wide Overview:** Total resource allocation across all nodes at a glance
- **📊 Per-Node Breakdown:** CPU/memory utilization with visual progress bars
- **📈 Headroom Calculation:** Shows remaining allocatable resources per node
- **⚠️ Intelligent Warnings:** Identifies nodes approaching capacity limits
- **📋 Detailed Node View:** Deep dive into specific nodes with pod-level breakdown
- **💡 Capacity Recommendations:** Actionable insights for scaling decisions
- **📊 Multiple Output Formats:** Terminal (colorized), JSON (scriptable), Markdown (reports)
- **🚦 CI/CD Friendly:** Exit codes (0=healthy, 1=warning, 2=critical, 3=error)
- **⚙️ Zero Dependencies:** Pure Python stdlib, wraps `kubectl` CLI

## Installation

```bash
./install.sh
```

This creates a symlink `~/bin/k8s-node-capacity` for system-wide access.

## Usage

```bash
# Summary view (shows high-utilization nodes)
k8s-node-capacity

# Show all nodes including healthy low-utilization ones
k8s-node-capacity --all

# Detailed view of specific node
k8s-node-capacity detail kube03

# Capacity recommendations
k8s-node-capacity recommend

# JSON output for scripting
k8s-node-capacity --json

# Markdown report
k8s-node-capacity --markdown > report.md

# Use specific kubectl context
k8s-node-capacity --context my-cluster
```

## Sample Output

### Summary View
```
Node Capacity Summary
======================================================================

Cluster Overview:
  Nodes: 6 | Pods: 99
  Status: 6 healthy, 0 warning, 0 critical, 0 not-ready
  CPU: 6.1 / 32.4 (18.7%)
  Memory: 5.4Gi / 72.1Gi (7.5%)

Per-Node Allocation:
----------------------------------------------------------------------

  ✓ km01 [control-plane]
    Pods: 12
    CPU:    [██████░░░░░░░░░░░░░░]  31.8% (1.1 / 3.4)
    Memory: [░░░░░░░░░░░░░░░░░░░░]   3.8% (539Mi / 14.0Gi)
    Headroom: CPU 2.3, Memory 13.5Gi

  ✓ kube03 [worker]
    Pods: 37
    CPU:    [█████░░░░░░░░░░░░░░░]  25.7% (1.9 / 7.4)
    Memory: [███░░░░░░░░░░░░░░░░░]  17.9% (2.6Gi / 14.8Gi)
    Headroom: CPU 5.5, Memory 12.1Gi
```

### Node Detail View
```
Node Detail: kube03
======================================================================

Status: ✓ Healthy
Roles: worker

Conditions:
  ✓ MemoryPressure: False
  ✓ DiskPressure: False
  ✓ PIDPressure: False
  ✓ Ready: True

Resources:
                   Requests  Allocatable     Capacity    Usage
  ------------ ------------ ------------ ------------ --------
  CPU                   1.9          7.4          8.0    25.7%
  Memory              2.6Gi       14.8Gi       15.6Gi    17.9%

Pods on this node: (37 total)
  Namespace            Pod                                      CPU     Memory
  -------------------- ----------------------------------- -------- ----------
  velero               velero-745b779c4d-nklg2                 500m      512Mi
  kube-system          calico-node-bg9wc                       150m       61Mi
  argocd               argocd-applicationset-controller-5      100m      128Mi
  ... and 34 more pods
```

### Recommendations
```
Capacity Recommendations
======================================================================

  ✗ [CRITICAL] 2 node(s) at >90% capacity: kube03, kube04
    → Consider adding nodes or rebalancing workloads

  ⚠ [WARNING] Cluster memory utilization at 82.5%
    → Consider adding memory capacity

  ℹ [INFO] 39 pod(s) have no resource requests
    → Add resource requests to enable proper scheduling
```

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | All nodes healthy |
| 1 | Warning - some nodes at >75% |
| 2 | Critical - nodes at >90% or NotReady |
| 3 | Error - failed to connect to cluster |

## Use Cases

### Daily Cluster Check
```bash
k8s-node-capacity
# Quick overview of cluster health and capacity
```

### Capacity Planning
```bash
k8s-node-capacity recommend
# Get actionable recommendations for scaling
```

### CI/CD Integration
```bash
if ! k8s-node-capacity --json > /dev/null; then
  echo "Cluster capacity issues detected"
  exit 1
fi
```

### Generate Report
```bash
k8s-node-capacity --markdown > cluster-capacity-$(date +%Y-%m-%d).md
```

### Pre-Deployment Check
```bash
# Check if cluster has headroom for new deployment
k8s-node-capacity detail kube03 | grep Headroom
```

## Technical Details

- **Resource Parsing:** Handles all Kubernetes resource formats (m, n for CPU; Ki, Mi, Gi, Ti for memory)
- **Pod Aggregation:** Correctly aggregates container + init container requests per pod
- **Parallel Execution:** Fast data gathering from kubectl
- **Status Classification:** 
  - Healthy: <75% utilization
  - Warning: 75-90% utilization  
  - Critical: >90% utilization
  - NotReady: Node condition not Ready

## Requirements

- Python 3.8+
- `kubectl` CLI configured with cluster access
- Cluster read permissions (get nodes, pods)

## License

MIT
