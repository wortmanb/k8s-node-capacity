#!/bin/bash
# Install k8s-node-capacity CLI tool

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${HOME}/bin"

# Create bin directory if needed
mkdir -p "$INSTALL_DIR"

# Make executable
chmod +x "$SCRIPT_DIR/k8s_node_capacity.py"

# Create symlink
ln -sf "$SCRIPT_DIR/k8s_node_capacity.py" "$INSTALL_DIR/k8s-node-capacity"

echo "✓ Installed k8s-node-capacity to $INSTALL_DIR/k8s-node-capacity"
echo ""
echo "Usage:"
echo "  k8s-node-capacity              # Summary view"
echo "  k8s-node-capacity --all        # Show all nodes"
echo "  k8s-node-capacity detail node1 # Node details"
echo "  k8s-node-capacity recommend    # Recommendations"
echo "  k8s-node-capacity --json       # JSON output"
