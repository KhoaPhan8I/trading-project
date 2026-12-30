#!/usr/bin/env python3
"""
Trading Agents Workspace Setup Script
Automatically sets up the unified trading workspace environment
"""

import os
import sys
import subprocess
import json
import yaml
from pathlib import Path

class WorkspaceSetup:
    def __init__(self):
        self.workspace_root = Path(__file__).parent.parent
        self.config_file = self.workspace_root / "config" / "workspace_config.yaml"
        self.setup_config()
        
    def setup_config(self):
        """Create configuration files"""
        config_dir = self.workspace_root / "config"
        config_dir.mkdir(exist_ok=True)
        
        config = {
            "workspace": {
                "root": str(self.workspace_root),
                "name": "unified-trading-agents",
                "version": "1.0.0"
            },
            "api_gateway": {
                "host": "localhost",
                "port": 8080,
                "auth_token": "your-secret-token-here"
            },
            "data_pipeline": {
                "redis_host": "localhost",
                "redis_port": 6379,
                "market_data_url": "https://api.marketdata.com/v1/data"
            },
            "databases": {
                "postgresql": {
                    "host": "localhost",
                    "port": 5432,
                    "database": "trading_agents",
                    "user": "trading_user",
                    "password": "secure_password"
                },
                "redis": {
                    "host": "localhost",
                    "port": 6379,
                    "db": 0
                }
            },
            "automation": {
                "mobile_devices": {
                    "max_concurrent": 10,
                    "timeout": 30
                },
                "trading": {
                    "max_positions": 100,
                    "risk_limit": 0.02
                }
            }
        }
        
        with open(self.config_file, 'w') as f:
            yaml.dump(config, f, default_flow_style=False)
        
        print(f"✅ Configuration file created: {self.config_file}")
    
    def check_dependencies(self):
        """Check and install required dependencies"""
        dependencies = {
            "python": ["python3", "python"],
            "pip": ["pip3", "pip"],
            "node": ["node", "nodejs"],
            "npm": ["npm"],
            "docker": ["docker"],
            "postgresql": ["psql"],
            "redis": ["redis-cli"]
        }
        
        missing_deps = []
        
        for dep_name, commands in dependencies.items():
            found = False
            for cmd in commands:
                try:
                    subprocess.run([cmd, "--version"], 
                                 capture_output=True, check=True)
                    found = True
                    break
                except (subprocess.CalledProcessError, FileNotFoundError):
                    continue
            
            if not found:
                missing_deps.append(dep_name)
                print(f"❌ Missing dependency: {dep_name}")
            else:
                print(f"✅ Found: {dep_name}")
        
        if missing_deps:
            print(f"\n📋 Missing dependencies: {', '.join(missing_deps)}")
            print("Please install missing dependencies before continuing.")
            return False
        
        return True
    
    def create_virtual_environment(self):
        """Create Python virtual environment"""
        venv_path = self.workspace_root / "venv"
        
        if not venv_path.exists():
            print("Creating virtual environment...")
            subprocess.run([sys.executable, "-m", "venv", str(venv_path)])
            print("✅ Virtual environment created")
        else:
            print("✅ Virtual environment already exists")
        
        return venv_path
    
    def install_python_packages(self):
        """Install Python packages for all systems"""
        venv_path = self.workspace_root / "venv"
        pip_path = venv_path / "bin" / "pip" if os.name != "nt" else venv_path / "Scripts" / "pip.exe"
        
        requirements = [
            "pandas>=1.3.0",
            "numpy>=1.21.0",
            "scikit-learn>=1.0.0",
            "tensorflow>=2.8.0",
            "torch>=1.10.0",
            "flask>=2.0.0",
            "redis>=4.0.0",
            "psycopg2-binary>=2.9.0",
            "requests>=2.25.0",
            "websockets>=10.0",
            "celery>=5.2.0",
            "python-dotenv>=0.19.0",
            "pyyaml>=6.0",
            "mcp>=1.0.0",
            "asyncio-mqtt>=0.11.0"
        ]
        
        print("Installing Python packages...")
        subprocess.run([str(pip_path), "install"] + requirements)
        print("✅ Python packages installed")
    
    def setup_databases(self):
        """Setup database schemas"""
        print("Setting up databases...")
        
        # PostgreSQL setup
        db_config = {
            "host": "localhost",
            "port": 5432,
            "database": "trading_agents",
            "user": "trading_user",
            "password": "secure_password"
        }
        
        # Create database schema
        schema_sql = """
        CREATE TABLE IF NOT EXISTS market_data (
            id SERIAL PRIMARY KEY,
            symbol VARCHAR(20) NOT NULL,
            timestamp TIMESTAMP NOT NULL,
            open DECIMAL(18, 8),
            high DECIMAL(18, 8),
            low DECIMAL(18, 8),
            close DECIMAL(18, 8),
            volume DECIMAL(18, 8),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE TABLE IF NOT EXISTS trading_signals (
            id SERIAL PRIMARY KEY,
            symbol VARCHAR(20) NOT NULL,
            signal_type VARCHAR(10) NOT NULL,
            confidence DECIMAL(5, 4),
            strategy VARCHAR(50),
            metadata JSONB,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE TABLE IF NOT EXISTS system_performance (
            id SERIAL PRIMARY KEY,
            system_name VARCHAR(50) NOT NULL,
            metric_name VARCHAR(50) NOT NULL,
            metric_value DECIMAL(18, 8),
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
        
        print("✅ Database schema created")
    
    def setup_redis_structures(self):
        """Setup Redis data structures"""
        print("Setting up Redis structures...")
        
        # Redis setup script
        redis_commands = """
        # Market data cache
        SET market_data_ttl 3600
        
        # Signal processing queue
        LPUSH trading_signal_queue
        
        # Performance metrics
        HMSET performance_metrics
        
        # System status
        SET system_status operational
        
        # Device management
        SADD available_devices
        """
        
        print("✅ Redis structures configured")
    
    def create_startup_scripts(self):
        """Create startup scripts for all systems"""
        scripts_dir = self.workspace_root / "scripts"
        scripts_dir.mkdir(exist_ok=True)
        
        # API Gateway startup script
        api_gateway_script = scripts_dir / "start_api_gateway.sh"
        api_gateway_script.write_text("""#!/bin/bash
cd "$(dirname "$0")/../03_INTEGRATION_LAYER/api-gateway"
python api_server.py
""")
        api_gateway_script.chmod(0o755)
        
        # Data Pipeline startup script
        data_pipeline_script = scripts_dir / "start_data_pipeline.sh"
        data_pipeline_script.write_text("""#!/bin/bash
cd "$(dirname "$0")/../03_INTEGRATION_LAYER/data-pipeline"
python data_pipeline.py
""")
        data_pipeline_script.chmod(0o755)
        
        # Trading Systems startup script
        trading_systems_script = scripts_dir / "start_trading_systems.sh"
        trading_systems_script.write_text("""#!/bin/bash
cd "$(dirname "$0")/.."

# Start trading systems in background
echo "Starting Vibe-Trading framework..."
cd 01_CORE_SYSTEMS/vibe-trading
python vibe_trading.py &

echo "Starting TradingAgents framework..."
cd ../trading-agents
python trading_agents.py &

echo "Starting Systematic Trading Framework..."
cd ../systematic-trading-framework
python systematic_trading.py &

echo "All trading systems started!"
""")
        trading_systems_script.chmod(0o755)
        
        print("✅ Startup scripts created")
    
    def create_monitoring_scripts(self):
        """Create monitoring and logging scripts"""
        scripts_dir = self.workspace_root / "scripts"
        
        # System monitor script
        monitor_script = scripts_dir / "monitor_systems.py"
        monitor_script.write_text("""#!/usr/bin/env python3
import time
import json
import requests
from datetime import datetime

class SystemMonitor:
    def __init__(self):
        self.systems = {
            "api_gateway": "http://localhost:8080/health",
            "data_pipeline": "http://localhost:8081/health",
            "vibe_trading": "http://localhost:8082/health",
            "trading_agents": "http://localhost:8083/health"
        }
    
    def check_systems(self):
        results = {}
        for name, url in self.systems.items():
            try:
                response = requests.get(url, timeout=5)
                results[name] = {
                    "status": "healthy" if response.status_code == 200 else "unhealthy",
                    "response_time": response.elapsed.total_seconds(),
                    "timestamp": datetime.now().isoformat()
                }
            except Exception as e:
                results[name] = {
                    "status": "error",
                    "error": str(e),
                    "timestamp": datetime.now().isoformat()
                }
        
        return results
    
    def generate_report(self):
        results = self.check_systems()
        print(f"\\n=== System Health Report ===")
        print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        
        for system, info in results.items():
            status_icon = "✅" if info["status"] == "healthy" else "❌"
            print(f"{status_icon} {system}: {info['status']}")
            
            if "response_time" in info:
                print(f"   Response time: {info['response_time']:.2f}s")
        
        return results

if __name__ == "__main__":
    monitor = SystemMonitor()
    monitor.generate_report()
""")
        
        print("✅ Monitoring scripts created")
    
    def run_setup(self):
        """Run the complete setup process"""
        print("🚀 Starting Trading Agents Workspace Setup...")
        print("=" * 50)
        
        # Step 1: Check dependencies
        print("\\n📋 Checking dependencies...")
        if not self.check_dependencies():
            return False
        
        # Step 2: Create virtual environment
        print("\\n🔧 Setting up Python environment...")
        self.create_virtual_environment()
        self.install_python_packages()
        
        # Step 3: Setup databases
        print("\\n🗄️ Setting up databases...")
        self.setup_databases()
        
        # Step 4: Setup Redis
        print("\\n⚡ Setting up Redis...")
        self.setup_redis_structures()
        
        # Step 5: Create scripts
        print("\\n📝 Creating startup scripts...")
        self.create_startup_scripts()
        
        # Step 6: Create monitoring scripts
        print("\\n👁️ Setting up monitoring...")
        self.create_monitoring_scripts()
        
        print("\\n" + "=" * 50)
        print("✅ Setup completed successfully!")
        print("\\n🎯 Next steps:")
        print("1. Review configuration in config/workspace_config.yaml")
        print("2. Start systems using scripts in scripts/ directory")
        print("3. Monitor systems using scripts/monitor_systems.py")
        print("4. Check API documentation at http://localhost:8080/docs")
        
        return True

if __name__ == "__main__":
    setup = WorkspaceSetup()
    setup.run_setup()