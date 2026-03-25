#!/usr/bin/env python3
"""Tests for k8s-node-capacity CLI."""

import json
import unittest
from k8s_node_capacity import (
    ResourceQuantity,
    NodeCapacity,
    PodResources,
    aggregate_resources,
)


class TestResourceQuantity(unittest.TestCase):
    """Test resource quantity parsing and formatting."""
    
    def test_parse_cpu_millicores(self):
        """Test parsing CPU in millicores."""
        q = ResourceQuantity.parse_cpu('500m')
        self.assertEqual(q.value, 500)
        self.assertEqual(q.unit, 'm')
    
    def test_parse_cpu_cores(self):
        """Test parsing CPU in whole cores."""
        q = ResourceQuantity.parse_cpu('2')
        self.assertEqual(q.value, 2000)
    
    def test_parse_cpu_fractional(self):
        """Test parsing fractional CPU."""
        q = ResourceQuantity.parse_cpu('1.5')
        self.assertEqual(q.value, 1500)
    
    def test_parse_cpu_nanocores(self):
        """Test parsing CPU in nanocores."""
        q = ResourceQuantity.parse_cpu('1000000000n')
        self.assertEqual(q.value, 1000)  # 1 core
    
    def test_parse_cpu_zero(self):
        """Test parsing zero CPU."""
        q = ResourceQuantity.parse_cpu('0')
        self.assertEqual(q.value, 0)
    
    def test_parse_memory_mebibytes(self):
        """Test parsing memory in MiB."""
        q = ResourceQuantity.parse_memory('512Mi')
        self.assertEqual(q.value, 512 * 1024 * 1024)
    
    def test_parse_memory_gibibytes(self):
        """Test parsing memory in GiB."""
        q = ResourceQuantity.parse_memory('2Gi')
        self.assertEqual(q.value, 2 * 1024 * 1024 * 1024)
    
    def test_parse_memory_kibibytes(self):
        """Test parsing memory in KiB."""
        q = ResourceQuantity.parse_memory('1000Ki')
        self.assertEqual(q.value, 1000 * 1024)
    
    def test_parse_memory_decimal(self):
        """Test parsing memory in decimal units."""
        q = ResourceQuantity.parse_memory('1G')
        self.assertEqual(q.value, 1000 * 1000 * 1000)
    
    def test_format_cpu_millicores(self):
        """Test formatting CPU as millicores."""
        q = ResourceQuantity(500, 'm')
        self.assertEqual(q.format_cpu(), '500m')
    
    def test_format_cpu_cores(self):
        """Test formatting CPU as cores."""
        q = ResourceQuantity(2500, 'm')
        self.assertEqual(q.format_cpu(), '2.5')
    
    def test_format_memory_mebibytes(self):
        """Test formatting memory as MiB."""
        q = ResourceQuantity(512 * 1024 * 1024, 'bytes')
        self.assertEqual(q.format_memory(), '512Mi')
    
    def test_format_memory_gibibytes(self):
        """Test formatting memory as GiB."""
        q = ResourceQuantity(2.5 * 1024 * 1024 * 1024, 'bytes')
        self.assertEqual(q.format_memory(), '2.5Gi')


class TestNodeCapacity(unittest.TestCase):
    """Test NodeCapacity class."""
    
    def test_cpu_request_percentage(self):
        """Test CPU request percentage calculation."""
        node = NodeCapacity(
            name='test-node',
            cpu_allocatable=ResourceQuantity(4000, 'm'),
            cpu_requests=ResourceQuantity(1000, 'm'),
        )
        self.assertEqual(node.cpu_request_pct, 25.0)
    
    def test_memory_request_percentage(self):
        """Test memory request percentage calculation."""
        node = NodeCapacity(
            name='test-node',
            memory_allocatable=ResourceQuantity(8 * 1024**3, 'bytes'),
            memory_requests=ResourceQuantity(2 * 1024**3, 'bytes'),
        )
        self.assertEqual(node.memory_request_pct, 25.0)
    
    def test_cpu_headroom(self):
        """Test CPU headroom calculation."""
        node = NodeCapacity(
            name='test-node',
            cpu_allocatable=ResourceQuantity(4000, 'm'),
            cpu_requests=ResourceQuantity(1000, 'm'),
        )
        self.assertEqual(node.cpu_headroom.value, 3000)
    
    def test_memory_headroom(self):
        """Test memory headroom calculation."""
        node = NodeCapacity(
            name='test-node',
            memory_allocatable=ResourceQuantity(8 * 1024**3, 'bytes'),
            memory_requests=ResourceQuantity(2 * 1024**3, 'bytes'),
        )
        self.assertEqual(node.memory_headroom.value, 6 * 1024**3)
    
    def test_status_healthy(self):
        """Test healthy status classification."""
        node = NodeCapacity(
            name='test-node',
            cpu_allocatable=ResourceQuantity(4000, 'm'),
            cpu_requests=ResourceQuantity(1000, 'm'),
            memory_allocatable=ResourceQuantity(8 * 1024**3, 'bytes'),
            memory_requests=ResourceQuantity(2 * 1024**3, 'bytes'),
            conditions={'Ready': 'True'},
        )
        self.assertEqual(node.status, 'Healthy')
    
    def test_status_warning(self):
        """Test warning status classification."""
        node = NodeCapacity(
            name='test-node',
            cpu_allocatable=ResourceQuantity(4000, 'm'),
            cpu_requests=ResourceQuantity(3200, 'm'),  # 80%
            memory_allocatable=ResourceQuantity(8 * 1024**3, 'bytes'),
            memory_requests=ResourceQuantity(2 * 1024**3, 'bytes'),
            conditions={'Ready': 'True'},
        )
        self.assertEqual(node.status, 'Warning')
    
    def test_status_critical(self):
        """Test critical status classification."""
        node = NodeCapacity(
            name='test-node',
            cpu_allocatable=ResourceQuantity(4000, 'm'),
            cpu_requests=ResourceQuantity(3800, 'm'),  # 95%
            memory_allocatable=ResourceQuantity(8 * 1024**3, 'bytes'),
            memory_requests=ResourceQuantity(2 * 1024**3, 'bytes'),
            conditions={'Ready': 'True'},
        )
        self.assertEqual(node.status, 'Critical')
    
    def test_status_not_ready(self):
        """Test not ready status classification."""
        node = NodeCapacity(
            name='test-node',
            cpu_allocatable=ResourceQuantity(4000, 'm'),
            cpu_requests=ResourceQuantity(1000, 'm'),
            memory_allocatable=ResourceQuantity(8 * 1024**3, 'bytes'),
            memory_requests=ResourceQuantity(2 * 1024**3, 'bytes'),
            conditions={'Ready': 'False'},
        )
        self.assertEqual(node.status, 'NotReady')


class TestAggregation(unittest.TestCase):
    """Test resource aggregation."""
    
    def test_aggregate_resources(self):
        """Test aggregating pod resources per node."""
        nodes = [
            NodeCapacity(name='node1'),
            NodeCapacity(name='node2'),
        ]
        
        pods = [
            PodResources(
                name='pod1', namespace='default', node='node1',
                cpu_request=ResourceQuantity(100, 'm'),
                cpu_limit=ResourceQuantity(200, 'm'),
                memory_request=ResourceQuantity(128 * 1024**2, 'bytes'),
                memory_limit=ResourceQuantity(256 * 1024**2, 'bytes'),
            ),
            PodResources(
                name='pod2', namespace='default', node='node1',
                cpu_request=ResourceQuantity(200, 'm'),
                cpu_limit=ResourceQuantity(400, 'm'),
                memory_request=ResourceQuantity(256 * 1024**2, 'bytes'),
                memory_limit=ResourceQuantity(512 * 1024**2, 'bytes'),
            ),
            PodResources(
                name='pod3', namespace='default', node='node2',
                cpu_request=ResourceQuantity(500, 'm'),
                cpu_limit=ResourceQuantity(1000, 'm'),
                memory_request=ResourceQuantity(512 * 1024**2, 'bytes'),
                memory_limit=ResourceQuantity(1024 * 1024**2, 'bytes'),
            ),
        ]
        
        nodes = aggregate_resources(nodes, pods)
        
        # Node 1 should have 2 pods
        self.assertEqual(nodes[0].pod_count, 2)
        self.assertEqual(nodes[0].cpu_requests.value, 300)
        self.assertEqual(nodes[0].memory_requests.value, 384 * 1024**2)
        
        # Node 2 should have 1 pod
        self.assertEqual(nodes[1].pod_count, 1)
        self.assertEqual(nodes[1].cpu_requests.value, 500)
        self.assertEqual(nodes[1].memory_requests.value, 512 * 1024**2)


class TestIntegration(unittest.TestCase):
    """Integration tests (require kubectl)."""
    
    def test_cli_help(self):
        """Test CLI help output."""
        import subprocess
        result = subprocess.run(
            ['python3', 'k8s_node_capacity.py', '--help'],
            capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn('Node Capacity Analyzer', result.stdout)


if __name__ == '__main__':
    unittest.main()
