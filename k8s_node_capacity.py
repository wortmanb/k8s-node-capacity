#!/usr/bin/env python3
"""
Kubernetes Node Capacity Analyzer

CLI tool for analyzing node-level resource allocation and capacity planning.
Shows CPU/memory requests vs allocatable resources per node, identifies
overcommitted nodes, and provides capacity planning insights.

Zero external dependencies - uses kubectl CLI.
"""

import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

# ANSI color codes
COLORS = {
    'reset': '\033[0m',
    'bold': '\033[1m',
    'red': '\033[91m',
    'green': '\033[92m',
    'yellow': '\033[93m',
    'blue': '\033[94m',
    'cyan': '\033[96m',
    'gray': '\033[90m',
}

# Disable colors if not a TTY
if not sys.stdout.isatty():
    COLORS = {k: '' for k in COLORS}


def color(text: str, c: str) -> str:
    """Apply color to text."""
    return f"{COLORS.get(c, '')}{text}{COLORS['reset']}"


@dataclass
class ResourceQuantity:
    """Kubernetes resource quantity (CPU or memory)."""
    value: float  # Normalized value (millicores for CPU, bytes for memory)
    unit: str  # 'm' for CPU, 'bytes' for memory
    
    @classmethod
    def parse_cpu(cls, cpu_str: str) -> 'ResourceQuantity':
        """Parse CPU quantity (e.g., '500m', '2', '1.5')."""
        if not cpu_str or cpu_str == '0':
            return cls(0, 'm')
        
        cpu_str = cpu_str.strip()
        if cpu_str.endswith('m'):
            return cls(float(cpu_str[:-1]), 'm')
        elif cpu_str.endswith('n'):
            return cls(float(cpu_str[:-1]) / 1_000_000, 'm')
        else:
            # Whole cores
            return cls(float(cpu_str) * 1000, 'm')
    
    @classmethod
    def parse_memory(cls, mem_str: str) -> 'ResourceQuantity':
        """Parse memory quantity (e.g., '512Mi', '2Gi', '1000000Ki')."""
        if not mem_str or mem_str == '0':
            return cls(0, 'bytes')
        
        mem_str = mem_str.strip()
        multipliers = {
            'Ki': 1024,
            'Mi': 1024 ** 2,
            'Gi': 1024 ** 3,
            'Ti': 1024 ** 4,
            'K': 1000,
            'M': 1000 ** 2,
            'G': 1000 ** 3,
            'T': 1000 ** 4,
        }
        
        for suffix, mult in multipliers.items():
            if mem_str.endswith(suffix):
                return cls(float(mem_str[:-len(suffix)]) * mult, 'bytes')
        
        # Plain bytes
        return cls(float(mem_str), 'bytes')
    
    def format_cpu(self) -> str:
        """Format CPU quantity for display."""
        if self.value >= 1000:
            return f"{self.value / 1000:.1f}"
        return f"{int(self.value)}m"
    
    def format_memory(self) -> str:
        """Format memory quantity for display."""
        if self.value >= 1024 ** 3:
            return f"{self.value / (1024 ** 3):.1f}Gi"
        elif self.value >= 1024 ** 2:
            return f"{self.value / (1024 ** 2):.0f}Mi"
        elif self.value >= 1024:
            return f"{self.value / 1024:.0f}Ki"
        return f"{int(self.value)}B"


@dataclass
class PodResources:
    """Resource requests/limits for a pod."""
    name: str
    namespace: str
    node: str
    cpu_request: ResourceQuantity
    cpu_limit: ResourceQuantity
    memory_request: ResourceQuantity
    memory_limit: ResourceQuantity
    status: str = 'Running'


@dataclass
class NodeCapacity:
    """Node capacity and allocation data."""
    name: str
    # Allocatable resources (what k8s can schedule)
    cpu_allocatable: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'm'))
    memory_allocatable: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'bytes'))
    # Capacity (total hardware)
    cpu_capacity: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'm'))
    memory_capacity: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'bytes'))
    # Current requests scheduled
    cpu_requests: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'm'))
    memory_requests: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'bytes'))
    # Current limits scheduled
    cpu_limits: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'm'))
    memory_limits: ResourceQuantity = field(default_factory=lambda: ResourceQuantity(0, 'bytes'))
    # Metadata
    roles: list = field(default_factory=list)
    conditions: dict = field(default_factory=dict)
    pods: list = field(default_factory=list)
    pod_count: int = 0
    
    @property
    def cpu_request_pct(self) -> float:
        """CPU request percentage of allocatable."""
        if self.cpu_allocatable.value == 0:
            return 0
        return (self.cpu_requests.value / self.cpu_allocatable.value) * 100
    
    @property
    def memory_request_pct(self) -> float:
        """Memory request percentage of allocatable."""
        if self.memory_allocatable.value == 0:
            return 0
        return (self.memory_requests.value / self.memory_allocatable.value) * 100
    
    @property
    def cpu_headroom(self) -> ResourceQuantity:
        """Remaining allocatable CPU."""
        return ResourceQuantity(
            max(0, self.cpu_allocatable.value - self.cpu_requests.value), 'm'
        )
    
    @property
    def memory_headroom(self) -> ResourceQuantity:
        """Remaining allocatable memory."""
        return ResourceQuantity(
            max(0, self.memory_allocatable.value - self.memory_requests.value), 'bytes'
        )
    
    @property
    def is_healthy(self) -> bool:
        """Check if node is Ready."""
        return self.conditions.get('Ready') == 'True'
    
    @property
    def status(self) -> str:
        """Overall node status."""
        if not self.is_healthy:
            return 'NotReady'
        if self.cpu_request_pct >= 90 or self.memory_request_pct >= 90:
            return 'Critical'
        if self.cpu_request_pct >= 75 or self.memory_request_pct >= 75:
            return 'Warning'
        return 'Healthy'


def run_kubectl(args: list, timeout: int = 30) -> tuple[bool, str]:
    """Run kubectl command and return (success, output)."""
    try:
        result = subprocess.run(
            ['kubectl'] + args,
            capture_output=True,
            text=True,
            timeout=timeout
        )
        if result.returncode != 0:
            return False, result.stderr.strip()
        return True, result.stdout.strip()
    except subprocess.TimeoutExpired:
        return False, 'Command timed out'
    except FileNotFoundError:
        return False, 'kubectl not found - please install kubectl'
    except Exception as e:
        return False, str(e)


def get_nodes() -> list[NodeCapacity]:
    """Get all nodes with capacity info."""
    success, output = run_kubectl([
        'get', 'nodes', '-o', 'json'
    ])
    
    if not success:
        print(f"{color('Error:', 'red')} Failed to get nodes: {output}", file=sys.stderr)
        return []
    
    try:
        data = json.loads(output)
    except json.JSONDecodeError as e:
        print(f"{color('Error:', 'red')} Failed to parse nodes JSON: {e}", file=sys.stderr)
        return []
    
    nodes = []
    for item in data.get('items', []):
        metadata = item.get('metadata', {})
        status = item.get('status', {})
        
        node = NodeCapacity(name=metadata.get('name', 'unknown'))
        
        # Parse roles from labels
        labels = metadata.get('labels', {})
        roles = []
        for label in labels:
            if label.startswith('node-role.kubernetes.io/'):
                role = label.split('/')[-1]
                if role:
                    roles.append(role)
        node.roles = roles if roles else ['worker']
        
        # Parse allocatable resources
        allocatable = status.get('allocatable', {})
        node.cpu_allocatable = ResourceQuantity.parse_cpu(allocatable.get('cpu', '0'))
        node.memory_allocatable = ResourceQuantity.parse_memory(allocatable.get('memory', '0'))
        
        # Parse capacity
        capacity = status.get('capacity', {})
        node.cpu_capacity = ResourceQuantity.parse_cpu(capacity.get('cpu', '0'))
        node.memory_capacity = ResourceQuantity.parse_memory(capacity.get('memory', '0'))
        
        # Parse conditions
        conditions = {}
        for cond in status.get('conditions', []):
            conditions[cond.get('type')] = cond.get('status')
        node.conditions = conditions
        
        nodes.append(node)
    
    return nodes


def get_pod_resources() -> list[PodResources]:
    """Get all pods with their resource requests/limits."""
    success, output = run_kubectl([
        'get', 'pods', '-A', '-o', 'json',
        '--field-selector=status.phase!=Succeeded,status.phase!=Failed'
    ])
    
    if not success:
        print(f"{color('Error:', 'red')} Failed to get pods: {output}", file=sys.stderr)
        return []
    
    try:
        data = json.loads(output)
    except json.JSONDecodeError as e:
        print(f"{color('Error:', 'red')} Failed to parse pods JSON: {e}", file=sys.stderr)
        return []
    
    pods = []
    for item in data.get('items', []):
        metadata = item.get('metadata', {})
        spec = item.get('spec', {})
        status = item.get('status', {})
        
        node_name = spec.get('nodeName', '')
        if not node_name:
            continue  # Skip unscheduled pods
        
        # Aggregate resources from all containers
        total_cpu_req = 0
        total_cpu_lim = 0
        total_mem_req = 0
        total_mem_lim = 0
        
        for container in spec.get('containers', []):
            resources = container.get('resources', {})
            requests = resources.get('requests', {})
            limits = resources.get('limits', {})
            
            if 'cpu' in requests:
                total_cpu_req += ResourceQuantity.parse_cpu(requests['cpu']).value
            if 'cpu' in limits:
                total_cpu_lim += ResourceQuantity.parse_cpu(limits['cpu']).value
            if 'memory' in requests:
                total_mem_req += ResourceQuantity.parse_memory(requests['memory']).value
            if 'memory' in limits:
                total_mem_lim += ResourceQuantity.parse_memory(limits['memory']).value
        
        # Include init containers in requests (they run sequentially, take max)
        init_cpu_req = 0
        init_mem_req = 0
        for container in spec.get('initContainers', []):
            resources = container.get('resources', {})
            requests = resources.get('requests', {})
            if 'cpu' in requests:
                init_cpu_req = max(init_cpu_req, ResourceQuantity.parse_cpu(requests['cpu']).value)
            if 'memory' in requests:
                init_mem_req = max(init_mem_req, ResourceQuantity.parse_memory(requests['memory']).value)
        
        # Pod requests = max(sum(containers), max(init_containers))
        total_cpu_req = max(total_cpu_req, init_cpu_req)
        total_mem_req = max(total_mem_req, init_mem_req)
        
        pod = PodResources(
            name=metadata.get('name', 'unknown'),
            namespace=metadata.get('namespace', 'default'),
            node=node_name,
            cpu_request=ResourceQuantity(total_cpu_req, 'm'),
            cpu_limit=ResourceQuantity(total_cpu_lim, 'm'),
            memory_request=ResourceQuantity(total_mem_req, 'bytes'),
            memory_limit=ResourceQuantity(total_mem_lim, 'bytes'),
            status=status.get('phase', 'Unknown')
        )
        pods.append(pod)
    
    return pods


def aggregate_resources(nodes: list[NodeCapacity], pods: list[PodResources]) -> list[NodeCapacity]:
    """Aggregate pod resources per node."""
    # Group pods by node
    pods_by_node = {}
    for pod in pods:
        if pod.node not in pods_by_node:
            pods_by_node[pod.node] = []
        pods_by_node[pod.node].append(pod)
    
    # Aggregate for each node
    for node in nodes:
        node_pods = pods_by_node.get(node.name, [])
        node.pods = node_pods
        node.pod_count = len(node_pods)
        
        total_cpu_req = sum(p.cpu_request.value for p in node_pods)
        total_cpu_lim = sum(p.cpu_limit.value for p in node_pods)
        total_mem_req = sum(p.memory_request.value for p in node_pods)
        total_mem_lim = sum(p.memory_limit.value for p in node_pods)
        
        node.cpu_requests = ResourceQuantity(total_cpu_req, 'm')
        node.cpu_limits = ResourceQuantity(total_cpu_lim, 'm')
        node.memory_requests = ResourceQuantity(total_mem_req, 'bytes')
        node.memory_limits = ResourceQuantity(total_mem_lim, 'bytes')
    
    return nodes


def format_bar(pct: float, width: int = 20) -> str:
    """Format a percentage bar."""
    filled = int(pct / 100 * width)
    filled = min(filled, width)
    bar = '█' * filled + '░' * (width - filled)
    
    if pct >= 90:
        return color(bar, 'red')
    elif pct >= 75:
        return color(bar, 'yellow')
    else:
        return color(bar, 'green')


def format_status_icon(status: str) -> str:
    """Format status as icon."""
    icons = {
        'Healthy': color('✓', 'green'),
        'Warning': color('⚠', 'yellow'),
        'Critical': color('✗', 'red'),
        'NotReady': color('⊘', 'red'),
    }
    return icons.get(status, '?')


def print_summary(nodes: list[NodeCapacity], show_all: bool = False):
    """Print summary view of all nodes."""
    print(f"\n{color('Node Capacity Summary', 'bold')}")
    print('=' * 70)
    
    # Cluster totals
    total_cpu_alloc = sum(n.cpu_allocatable.value for n in nodes)
    total_cpu_req = sum(n.cpu_requests.value for n in nodes)
    total_mem_alloc = sum(n.memory_allocatable.value for n in nodes)
    total_mem_req = sum(n.memory_requests.value for n in nodes)
    total_pods = sum(n.pod_count for n in nodes)
    
    healthy = sum(1 for n in nodes if n.status == 'Healthy')
    warning = sum(1 for n in nodes if n.status == 'Warning')
    critical = sum(1 for n in nodes if n.status == 'Critical')
    not_ready = sum(1 for n in nodes if n.status == 'NotReady')
    
    print(f"\n{color('Cluster Overview:', 'cyan')}")
    print(f"  Nodes: {len(nodes)} | Pods: {total_pods}")
    print(f"  Status: {color(str(healthy), 'green')} healthy, "
          f"{color(str(warning), 'yellow')} warning, "
          f"{color(str(critical), 'red')} critical, "
          f"{color(str(not_ready), 'red')} not-ready")
    
    if total_cpu_alloc > 0:
        cluster_cpu_pct = (total_cpu_req / total_cpu_alloc) * 100
        print(f"  CPU: {ResourceQuantity(total_cpu_req, 'm').format_cpu()} / "
              f"{ResourceQuantity(total_cpu_alloc, 'm').format_cpu()} "
              f"({cluster_cpu_pct:.1f}%)")
    
    if total_mem_alloc > 0:
        cluster_mem_pct = (total_mem_req / total_mem_alloc) * 100
        print(f"  Memory: {ResourceQuantity(total_mem_req, 'bytes').format_memory()} / "
              f"{ResourceQuantity(total_mem_alloc, 'bytes').format_memory()} "
              f"({cluster_mem_pct:.1f}%)")
    
    # Per-node details
    print(f"\n{color('Per-Node Allocation:', 'cyan')}")
    print('-' * 70)
    
    # Sort by utilization (highest first)
    sorted_nodes = sorted(nodes, key=lambda n: max(n.cpu_request_pct, n.memory_request_pct), reverse=True)
    
    for node in sorted_nodes:
        if not show_all and node.status == 'Healthy' and node.cpu_request_pct < 50 and node.memory_request_pct < 50:
            continue
        
        status_icon = format_status_icon(node.status)
        roles_str = ','.join(node.roles) if node.roles else 'worker'
        
        print(f"\n  {status_icon} {color(node.name, 'bold')} [{roles_str}]")
        print(f"    Pods: {node.pod_count}")
        
        # CPU bar
        cpu_bar = format_bar(node.cpu_request_pct)
        print(f"    CPU:    [{cpu_bar}] {node.cpu_request_pct:5.1f}% "
              f"({node.cpu_requests.format_cpu()} / {node.cpu_allocatable.format_cpu()})")
        
        # Memory bar
        mem_bar = format_bar(node.memory_request_pct)
        print(f"    Memory: [{mem_bar}] {node.memory_request_pct:5.1f}% "
              f"({node.memory_requests.format_memory()} / {node.memory_allocatable.format_memory()})")
        
        # Headroom
        print(f"    Headroom: CPU {node.cpu_headroom.format_cpu()}, "
              f"Memory {node.memory_headroom.format_memory()}")
    
    # Show count of hidden nodes
    hidden = len(nodes) - len([n for n in sorted_nodes if show_all or n.status != 'Healthy' or n.cpu_request_pct >= 50 or n.memory_request_pct >= 50])
    if hidden > 0 and not show_all:
        print(f"\n  {color(f'({hidden} healthy nodes with <50% utilization hidden, use --all to show)', 'gray')}")
    
    print()


def print_detail(nodes: list[NodeCapacity], node_name: str):
    """Print detailed view for a single node."""
    node = next((n for n in nodes if n.name == node_name), None)
    if not node:
        print(f"{color('Error:', 'red')} Node '{node_name}' not found", file=sys.stderr)
        return
    
    status_icon = format_status_icon(node.status)
    roles_str = ','.join(node.roles) if node.roles else 'worker'
    
    print(f"\n{color('Node Detail:', 'bold')} {node.name}")
    print('=' * 70)
    
    print(f"\n{color('Status:', 'cyan')} {status_icon} {node.status}")
    print(f"{color('Roles:', 'cyan')} {roles_str}")
    
    # Conditions
    print(f"\n{color('Conditions:', 'cyan')}")
    for cond, status in node.conditions.items():
        icon = color('✓', 'green') if status == 'True' else color('✗', 'red')
        if cond in ('Ready',) and status == 'True':
            icon = color('✓', 'green')
        elif cond in ('MemoryPressure', 'DiskPressure', 'PIDPressure') and status == 'False':
            icon = color('✓', 'green')
        elif cond in ('MemoryPressure', 'DiskPressure', 'PIDPressure') and status == 'True':
            icon = color('✗', 'red')
        print(f"  {icon} {cond}: {status}")
    
    # Resources
    print(f"\n{color('Resources:', 'cyan')}")
    print(f"  {'':12} {'Requests':>12} {'Allocatable':>12} {'Capacity':>12} {'Usage':>8}")
    print(f"  {'-'*12} {'-'*12} {'-'*12} {'-'*12} {'-'*8}")
    
    print(f"  {'CPU':12} {node.cpu_requests.format_cpu():>12} "
          f"{node.cpu_allocatable.format_cpu():>12} "
          f"{node.cpu_capacity.format_cpu():>12} "
          f"{node.cpu_request_pct:>7.1f}%")
    
    print(f"  {'Memory':12} {node.memory_requests.format_memory():>12} "
          f"{node.memory_allocatable.format_memory():>12} "
          f"{node.memory_capacity.format_memory():>12} "
          f"{node.memory_request_pct:>7.1f}%")
    
    # Top pods by resource usage
    if node.pods:
        print(f"\n{color('Pods on this node:', 'cyan')} ({node.pod_count} total)")
        
        # Sort by CPU request
        sorted_pods = sorted(node.pods, key=lambda p: p.cpu_request.value, reverse=True)[:10]
        
        print(f"  {'Namespace':<20} {'Pod':<35} {'CPU':>8} {'Memory':>10}")
        print(f"  {'-'*20} {'-'*35} {'-'*8} {'-'*10}")
        
        for pod in sorted_pods:
            ns = pod.namespace[:19] if len(pod.namespace) > 19 else pod.namespace
            name = pod.name[:34] if len(pod.name) > 34 else pod.name
            print(f"  {ns:<20} {name:<35} "
                  f"{pod.cpu_request.format_cpu():>8} "
                  f"{pod.memory_request.format_memory():>10}")
        
        if len(node.pods) > 10:
            print(f"  {color(f'... and {len(node.pods) - 10} more pods', 'gray')}")
    
    print()


def print_recommendations(nodes: list[NodeCapacity]):
    """Print capacity planning recommendations."""
    print(f"\n{color('Capacity Recommendations', 'bold')}")
    print('=' * 70)
    
    issues = []
    
    # Check for critical/warning nodes
    critical_nodes = [n for n in nodes if n.status == 'Critical']
    warning_nodes = [n for n in nodes if n.status == 'Warning']
    not_ready_nodes = [n for n in nodes if n.status == 'NotReady']
    
    if not_ready_nodes:
        issues.append({
            'severity': 'critical',
            'message': f"{len(not_ready_nodes)} node(s) not ready: {', '.join(n.name for n in not_ready_nodes)}",
            'action': 'Investigate node health immediately'
        })
    
    if critical_nodes:
        issues.append({
            'severity': 'critical',
            'message': f"{len(critical_nodes)} node(s) at >90% capacity: {', '.join(n.name for n in critical_nodes)}",
            'action': 'Consider adding nodes or rebalancing workloads'
        })
    
    if warning_nodes:
        issues.append({
            'severity': 'warning',
            'message': f"{len(warning_nodes)} node(s) at >75% capacity: {', '.join(n.name for n in warning_nodes)}",
            'action': 'Monitor closely, plan for scaling'
        })
    
    # Check cluster-wide utilization
    total_cpu_alloc = sum(n.cpu_allocatable.value for n in nodes)
    total_cpu_req = sum(n.cpu_requests.value for n in nodes)
    total_mem_alloc = sum(n.memory_allocatable.value for n in nodes)
    total_mem_req = sum(n.memory_requests.value for n in nodes)
    
    if total_cpu_alloc > 0:
        cluster_cpu_pct = (total_cpu_req / total_cpu_alloc) * 100
        if cluster_cpu_pct > 80:
            issues.append({
                'severity': 'warning',
                'message': f'Cluster CPU utilization at {cluster_cpu_pct:.1f}%',
                'action': 'Consider adding CPU capacity'
            })
    
    if total_mem_alloc > 0:
        cluster_mem_pct = (total_mem_req / total_mem_alloc) * 100
        if cluster_mem_pct > 80:
            issues.append({
                'severity': 'warning',
                'message': f'Cluster memory utilization at {cluster_mem_pct:.1f}%',
                'action': 'Consider adding memory capacity'
            })
    
    # Check for imbalanced nodes
    if len(nodes) >= 2:
        cpu_pcts = [n.cpu_request_pct for n in nodes if n.is_healthy]
        if cpu_pcts:
            cpu_spread = max(cpu_pcts) - min(cpu_pcts)
            if cpu_spread > 40:
                issues.append({
                    'severity': 'info',
                    'message': f'CPU allocation spread of {cpu_spread:.0f}% across nodes',
                    'action': 'Consider using pod anti-affinity or topology spread constraints'
                })
    
    # Check for pods without requests
    pods_without_requests = []
    for node in nodes:
        for pod in node.pods:
            if pod.cpu_request.value == 0 and pod.memory_request.value == 0:
                pods_without_requests.append(f"{pod.namespace}/{pod.name}")
    
    if pods_without_requests:
        issues.append({
            'severity': 'info',
            'message': f'{len(pods_without_requests)} pod(s) have no resource requests',
            'action': 'Add resource requests to enable proper scheduling'
        })
    
    # Print issues
    if not issues:
        print(f"\n  {color('✓', 'green')} No capacity issues detected")
    else:
        for issue in issues:
            if issue['severity'] == 'critical':
                icon = color('✗', 'red')
                sev = color('[CRITICAL]', 'red')
            elif issue['severity'] == 'warning':
                icon = color('⚠', 'yellow')
                sev = color('[WARNING]', 'yellow')
            else:
                icon = color('ℹ', 'blue')
                sev = color('[INFO]', 'blue')
            
            print(f"\n  {icon} {sev} {issue['message']}")
            print(f"    → {issue['action']}")
    
    print()


def output_json(nodes: list[NodeCapacity]):
    """Output as JSON."""
    data = {
        'timestamp': datetime.now().isoformat(),
        'cluster': {
            'total_nodes': len(nodes),
            'healthy_nodes': sum(1 for n in nodes if n.status == 'Healthy'),
            'total_pods': sum(n.pod_count for n in nodes),
            'cpu_allocatable_millicores': sum(n.cpu_allocatable.value for n in nodes),
            'cpu_requests_millicores': sum(n.cpu_requests.value for n in nodes),
            'memory_allocatable_bytes': sum(n.memory_allocatable.value for n in nodes),
            'memory_requests_bytes': sum(n.memory_requests.value for n in nodes),
        },
        'nodes': []
    }
    
    for node in nodes:
        data['nodes'].append({
            'name': node.name,
            'roles': node.roles,
            'status': node.status,
            'is_healthy': node.is_healthy,
            'pod_count': node.pod_count,
            'cpu': {
                'allocatable_millicores': node.cpu_allocatable.value,
                'requests_millicores': node.cpu_requests.value,
                'request_percentage': round(node.cpu_request_pct, 1),
                'headroom_millicores': node.cpu_headroom.value,
            },
            'memory': {
                'allocatable_bytes': node.memory_allocatable.value,
                'requests_bytes': node.memory_requests.value,
                'request_percentage': round(node.memory_request_pct, 1),
                'headroom_bytes': node.memory_headroom.value,
            },
            'conditions': node.conditions,
        })
    
    print(json.dumps(data, indent=2))


def output_markdown(nodes: list[NodeCapacity]):
    """Output as Markdown."""
    total_cpu_alloc = sum(n.cpu_allocatable.value for n in nodes)
    total_cpu_req = sum(n.cpu_requests.value for n in nodes)
    total_mem_alloc = sum(n.memory_allocatable.value for n in nodes)
    total_mem_req = sum(n.memory_requests.value for n in nodes)
    
    print("# Kubernetes Node Capacity Report")
    print(f"\n*Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*")
    
    print("\n## Cluster Summary")
    print(f"- **Nodes:** {len(nodes)}")
    print(f"- **Pods:** {sum(n.pod_count for n in nodes)}")
    
    if total_cpu_alloc > 0:
        cluster_cpu_pct = (total_cpu_req / total_cpu_alloc) * 100
        print(f"- **CPU:** {ResourceQuantity(total_cpu_req, 'm').format_cpu()} / "
              f"{ResourceQuantity(total_cpu_alloc, 'm').format_cpu()} ({cluster_cpu_pct:.1f}%)")
    
    if total_mem_alloc > 0:
        cluster_mem_pct = (total_mem_req / total_mem_alloc) * 100
        print(f"- **Memory:** {ResourceQuantity(total_mem_req, 'bytes').format_memory()} / "
              f"{ResourceQuantity(total_mem_alloc, 'bytes').format_memory()} ({cluster_mem_pct:.1f}%)")
    
    print("\n## Node Details")
    print("\n| Node | Roles | Status | CPU % | Memory % | Pods |")
    print("|------|-------|--------|-------|----------|------|")
    
    for node in sorted(nodes, key=lambda n: n.name):
        roles = ','.join(node.roles)
        status_emoji = {'Healthy': '🟢', 'Warning': '🟡', 'Critical': '🔴', 'NotReady': '⚫'}.get(node.status, '❓')
        print(f"| {node.name} | {roles} | {status_emoji} {node.status} | "
              f"{node.cpu_request_pct:.1f}% | {node.memory_request_pct:.1f}% | {node.pod_count} |")
    
    # Recommendations
    critical = [n for n in nodes if n.status in ('Critical', 'NotReady')]
    warning = [n for n in nodes if n.status == 'Warning']
    
    if critical or warning:
        print("\n## Recommendations")
        if critical:
            print(f"- ⚠️ **Critical:** {len(critical)} node(s) need immediate attention")
        if warning:
            print(f"- ⚡ **Warning:** {len(warning)} node(s) approaching capacity")


def main():
    parser = argparse.ArgumentParser(
        description='Kubernetes Node Capacity Analyzer',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                  # Summary view (high-utilization nodes)
  %(prog)s --all            # Show all nodes
  %(prog)s detail node1     # Detailed view of specific node
  %(prog)s recommend        # Capacity recommendations
  %(prog)s --json           # JSON output for scripting
  %(prog)s --markdown       # Markdown report
"""
    )
    
    parser.add_argument('command', nargs='?', default='summary',
                       choices=['summary', 'detail', 'recommend'],
                       help='Command to run (default: summary)')
    parser.add_argument('node', nargs='?', help='Node name for detail command')
    parser.add_argument('--all', '-a', action='store_true',
                       help='Show all nodes including healthy low-utilization ones')
    parser.add_argument('--json', action='store_true',
                       help='Output as JSON')
    parser.add_argument('--markdown', action='store_true',
                       help='Output as Markdown')
    parser.add_argument('--context', help='Kubernetes context to use')
    
    args = parser.parse_args()
    
    # Set context if specified
    if args.context:
        success, _ = run_kubectl(['config', 'use-context', args.context])
        if not success:
            print(f"{color('Error:', 'red')} Failed to switch context", file=sys.stderr)
            sys.exit(3)
    
    # Gather data
    nodes = get_nodes()
    if not nodes:
        sys.exit(3)
    
    pods = get_pod_resources()
    nodes = aggregate_resources(nodes, pods)
    
    # Determine exit code
    has_critical = any(n.status in ('Critical', 'NotReady') for n in nodes)
    has_warning = any(n.status == 'Warning' for n in nodes)
    
    # Output
    if args.json:
        output_json(nodes)
    elif args.markdown:
        output_markdown(nodes)
    elif args.command == 'detail':
        if not args.node:
            parser.error('Node name required for detail command')
        print_detail(nodes, args.node)
    elif args.command == 'recommend':
        print_recommendations(nodes)
    else:
        print_summary(nodes, show_all=args.all)
    
    # Exit codes
    if has_critical:
        sys.exit(2)
    elif has_warning:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()
