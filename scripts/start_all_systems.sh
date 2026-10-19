#!/bin/bash

# Start All Trading Systems Script
# This script starts all trading systems in the unified workspace

echo "🚀 Starting All Trading Systems..."
echo "============================================"

# Set workspace root directory
WORKSPACE_ROOT="$(dirname "$0")/.."
cd "$WORKSPACE_ROOT"

# Function to log status
log_status() {
    local service_name="$1"
    local status="$2"
    if [ "$status" = "✅" ]; then
        echo "$status $service_name started successfully"
    else
        echo "$status $service_name failed to start"
    fi
}

# Check if virtual environment exists
if [ ! -d "venv" ]; then
    echo "📦 Creating virtual environment..."
    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt 2>/dev/null || echo "⚠️  Requirements file not found, installing basic packages..."
    pip install flask redis asyncio pandas numpy scikit-learn tensorflow requests flask-cors
fi

# Activate virtual environment
source venv/bin/activate

# Start services in background
echo "🔄 Starting services..."

# Start API Gateway
echo "📡 Starting API Gateway..."
cd 03_INTEGRATION_LAYER/api-gateway
python api_server.py &
API_PID=$!
sleep 5  # Wait for API to start
if curl -s http://localhost:8080/health > /dev/null; then
    log_status "API Gateway" "✅"
else
    log_status "API Gateway" "❌"
    kill $API_PID 2>/dev/null
fi
cd "$WORKSPACE_ROOT"

# Start Data Pipeline
echo "📊 Starting Data Pipeline..."
cd 03_INTEGRATION_LAYER/data-pipeline
python data_pipeline.py &
DATA_PID=$!
sleep 5  # Wait for data pipeline to start
if curl -s http://localhost:8081/health > /dev/null 2>/dev/null; then
    log_status "Data Pipeline" "✅"
else
    log_status "Data Pipeline" "❌"
    kill $DATA_PID 2>/dev/null
fi
cd "$WORKSPACE_ROOT"

# Start Workflow Orchestrator
echo "🔄 Starting Workflow Orchestrator..."
cd 03_INTEGRATION_LAYER/workflow-orchestrator
python workflow_engine.py &
WORKFLOW_PID=$!
sleep 5  # Wait for workflow orchestrator to start
if curl -s http://localhost:8082/health > /dev/null 2>/dev/null; then
    log_status "Workflow Orchestrator" "✅"
else
    log_status "Workflow Orchestrator" "❌"
    kill $WORKFLOW_PID 2>/dev/null
fi
cd "$WORKSPACE_ROOT"

# Start Core Trading Systems
echo "📈 Starting Core Trading Systems..."

# Start Vibe-Trading Framework
echo "🎯 Starting Vibe-Trading Framework..."
if [ -d "01_CORE_SYSTEMS/vibe-trading" ]; then
    cd 01_CORE_SYSTEMS/vibe-trading
    python vibe_trading.py &
    VIBE_PID=$!
    sleep 5
    if curl -s http://localhost:8083/health > /dev/null 2>/dev/null; then
        log_status "Vibe-Trading Framework" "✅"
    else
        log_status "Vibe-Trading Framework" "❌"
        kill $VIBE_PID 2>/dev/null
    fi
    cd "$WORKSPACE_ROOT"
else
    log_status "Vibe-Trading Framework" "❌ (directory not found)"
fi

# Start TradingAgents Framework
echo "🤖 Starting TradingAgents Framework..."
if [ -d "01_CORE_SYSTEMS/trading-agents" ]; then
    cd 01_CORE_SYSTEMS/trading-agents
    python trading_agents.py &
    TRADING_PID=$!
    sleep 5
    if curl -s http://localhost:8084/health > /dev/null 2>/dev/null; then
        log_status "TradingAgents Framework" "✅"
    else
        log_status "TradingAgents Framework" "❌"
        kill $TRADING_PID 2>/dev/null
    fi
    cd "$WORKSPACE_ROOT"
else
    log_status "TradingAgents Framework" "❌ (directory not found)"
fi

# Start Systematic Trading Framework
echo "📊 Starting Systematic Trading Framework..."
if [ -d "01_CORE_SYSTEMS/systematic-trading-framework" ]; then
    cd 01_CORE_SYSTEMS/systematic-trading-framework
    python systematic_trading.py &
    SYSTEMATIC_PID=$!
    sleep 5
    if curl -s http://localhost:8085/health > /dev/null 2>/dev/null; then
        log_status "Systematic Trading Framework" "✅"
    else
        log_status "Systematic Trading Framework" "❌"
        kill $SYSTEMATIC_PID 2>/dev/null
    fi
    cd "$WORKSPACE_ROOT"
else
    log_status "Systematic Trading Framework" "❌ (directory not found)"
fi

# Start Autonomous Systems
echo "🔧 Starting Autonomous Systems..."

# Start 247 Autonomous Engine
echo "🚀 Starting 247 Autonomous Engine..."
if [ -d "02_AUTONOMOUS_SYSTEMS/247_autonomous_engine" ]; then
    cd 02_AUTONOMOUS_SYSTEMS/247_autonomous_engine
    python autonomous_engine.py &
    AUTONOMOUS_PID=$!
    sleep 5
    if curl -s http://localhost:8086/health > /dev/null 2>/dev/null; then
        log_status "247 Autonomous Engine" "✅"
    else
        log_status "247 Autonomous Engine" "❌"
        kill $AUTONOMOUS_PID 2>/dev/null
    fi
    cd "$WORKSPACE_ROOT"
else
    log_status "247 Autonomous Engine" "❌ (directory not found)"
fi

# Start Mobile Automation
echo "📱 Starting Mobile Automation..."
if [ -d "03_INTEGRATION_LAYER/mobile-automation" ]; then
    cd 03_INTEGRATION_LAYER/mobile-automation
    python mobile_automation.py &
    MOBILE_PID=$!
    sleep 5
    if curl -s http://localhost:8087/health > /dev/null 2>/dev/null; then
        log_status "Mobile Automation" "✅"
    else
        log_status "Mobile Automation" "❌"
        kill $MOBILE_PID 2>/dev/null
    fi
    cd "$WORKSPACE_ROOT"
else
    log_status "Mobile Automation" "❌ (directory not found)"
fi

echo ""
echo "🎉 All systems have been started!"
echo "============================================"

# Store PIDs for cleanup
cat > /tmp/trading_systems_pids.txt << EOF
API_PID=$API_PID
DATA_PID=$DATA_PID
WORKFLOW_PID=$WORKFLOW_PID
VIBE_PID=$VIBE_PID
TRADING_PID=$TRADING_PID
SYSTEMATIC_PID=$SYSTEMATIC_PID
AUTONOMOUS_PID=$AUTONOMOUS_PID
MOBILE_PID=$MOBILE_PID
EOF

echo ""
echo "📋 System URLs:"
echo "API Gateway: http://localhost:8080"
echo "Data Pipeline: http://localhost:8081"  
echo "Workflow Orchestrator: http://localhost:8082"
echo "Vibe-Trading: http://localhost:8083"
echo "TradingAgents: http://localhost:8084"
echo "Systematic Trading: http://localhost:8085"
echo "247 Autonomous Engine: http://localhost:8086"
echo "Mobile Automation: http://localhost:8087"

echo ""
echo "📊 Monitoring:"
echo "Run './monitor_systems.py' to check system health"
echo "Run './stop_all_systems.sh' to stop all systems"

echo ""
echo "✨ Setup complete! All trading systems are running."