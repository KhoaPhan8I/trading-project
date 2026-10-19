#!/bin/bash

# Stop All Trading Systems Script
# This script stops all trading systems running in the unified workspace

echo "🛑 Stopping All Trading Systems..."
echo "============================================"

# Load PIDs from file
if [ -f "/tmp/trading_systems_pids.txt" ]; then
    source /tmp/trading_systems_pids.txt
    rm /tmp/trading_systems_pids.txt
else
    echo "⚠️  PID file not found. Searching for running processes..."
    # Try to find and kill processes
    PIDS=$(pgrep -f "api_server|data_pipeline|workflow_engine|vibe_trading|trading_agents|systematic_trading|autonomous_engine|mobile_automation")
    if [ -n "$PIDS" ]; then
        echo "Found running processes: $PIDS"
        echo $PIDS | xargs kill -TERM
        echo "✅ Sent termination signals to processes"
    else
        echo "❌ No trading system processes found"
        exit 1
    fi
fi

# Function to kill process
kill_process() {
    local name="$1"
    local pid="$2"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill -TERM "$pid" 2>/dev/null
        if kill -0 "$pid" 2>/dev/null; then
            sleep 2
            kill -KILL "$pid" 2>/dev/null
        fi
        echo "✅ $name stopped (PID: $pid)"
    else
        echo "⚠️  $name not running or already stopped"
    fi
}

# Kill all processes if they exist
kill_process "API Gateway" "$API_PID"
kill_process "Data Pipeline" "$DATA_PID"
kill_process "Workflow Orchestrator" "$WORKFLOW_PID"
kill_process "Vibe-Trading Framework" "$VIBE_PID"
kill_process "TradingAgents Framework" "$TRADING_PID"
kill_process "Systematic Trading Framework" "$SYSTEMATIC_PID"
kill_process "247 Autonomous Engine" "$AUTONOMOUS_PID"
kill_process "Mobile Automation" "$MOBILE_PID"

# Clean up any remaining processes
echo "🧹 Cleaning up remaining processes..."
REMAINING=$(pgrep -f "python.*api_server|python.*data_pipeline|python.*workflow_engine|python.*vibe_trading|python.*trading_agents|python.*systematic_trading|python.*autonomous_engine|python.*mobile_automation")
if [ -n "$REMAINING" ]; then
    echo "Found remaining processes: $REMAINING"
    echo $REMAINING | xargs kill -KILL
    echo "✅ Force killed remaining processes"
fi

# Check if Redis needs to be stopped
if pgrep redis-server > /dev/null; then
    echo "🔄 Stopping Redis..."
    redis-cli shutdown 2>/dev/null || killall redis-server 2>/dev/null
    echo "✅ Redis stopped"
fi

echo ""
echo "🎉 All trading systems have been stopped!"
echo "============================================"

# Check port usage
echo "🔍 Checking port usage:"
PORTS=(8080 8081 8082 8083 8084 8085 8086 8087)
for port in "${PORTS[@]}"; do
    if netstat -tuln 2>/dev/null | grep ":$port " > /dev/null; then
        echo "⚠️  Port $port is still in use"
    else
        echo "✅ Port $port is free"
    fi
done

echo ""
echo "✨ Cleanup complete!"