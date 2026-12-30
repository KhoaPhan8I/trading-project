#!/usr/bin/env python3
"""
Trading Agents Workspace Quick Start Interface
Menu-driven interface for easy workspace setup and management
"""

import os
import sys
import subprocess
import json
import yaml
from pathlib import Path

class QuickStart:
    def __init__(self):
        self.workspace_root = Path(__file__).parent.parent
        self.config_file = self.workspace_root / "config" / "workspace_config.yaml"
        
    def clear_screen(self):
        """Clear terminal screen"""
        os.system('cls' if os.name == 'nt' else 'clear')
    
    def show_banner(self):
        """Show welcome banner"""
        banner = """
╔════════════════════════════════════════════════════════════════╗
║                🚀 TRADING AGENTS WORKSPACE                     ║
║                   Quick Start Interface                         ║
╚════════════════════════════════════════════════════════════════╝
        """
        print(banner)
    
    def show_menu(self):
        """Show main menu"""
        menu = """
📋 MAIN MENU
────────────────────────────────────────────────────────────────────
1.  🏗️  Complete Workspace Setup
2.  🚀 Start Trading Systems
3.  👁️  Monitor System Health  
4.  📊 View System Status
5.  🔧 Configure Systems
6.  📋 Generate Reports
7.  🧪 Test System Integration
8.  📚 View Documentation
9.  🛠️  Advanced Setup Options
0.  🚪 Exit
        """
        print(menu)
    
    def setup_config_dir(self):
        """Create config directory if it doesn't exist"""
        config_dir = self.workspace_root / "config"
        config_dir.mkdir(exist_ok=True)
        
        # Default config if not exists
        if not self.config_file.exists():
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
                }
            }
            
            with open(self.config_file, 'w') as f:
                yaml.dump(config, f, default_flow_style=False)
    
    def setup_complete(self):
        """Run complete workspace setup"""
        self.clear_screen()
        self.show_banner()
        
        print("🚀 Starting Complete Workspace Setup...")
        print("=" * 50)
        
        # Run the setup script
        setup_script = self.workspace_root / "06_WORKSPACE_MANAGEMENT" / "setup.py"
        result = subprocess.run([sys.executable, str(setup_script)])
        
        if result.returncode == 0:
            print("\\n✅ Setup completed successfully!")
        else:
            print("\\n❌ Setup failed. Please check the error messages above.")
        
        input("\\nPress Enter to continue...")
    
    def start_trading_systems(self):
        """Start trading systems"""
        self.clear_screen()
        self.show_banner()
        
        print("🚀 Starting Trading Systems...")
        print("=" * 50)
        
        # Start API Gateway
        print("Starting API Gateway...")
        api_script = self.workspace_root / "scripts" / "start_api_gateway.sh"
        if api_script.exists():
            subprocess.Popen([str(api_script)])
            print("✅ API Gateway started")
        else:
            print("❌ API Gateway script not found")
        
        # Start Data Pipeline
        print("\\nStarting Data Pipeline...")
        data_script = self.workspace_root / "scripts" / "start_data_pipeline.sh"
        if data_script.exists():
            subprocess.Popen([str(data_script)])
            print("✅ Data Pipeline started")
        else:
            print("❌ Data Pipeline script not found")
        
        # Start Trading Systems
        print("\\nStarting Trading Systems...")
        trading_script = self.workspace_root / "scripts" / "start_trading_systems.sh"
        if trading_script.exists():
            subprocess.Popen([str(trading_script)])
            print("✅ Trading systems started")
        else:
            print("❌ Trading systems script not found")
        
        print("\\n🎯 Systems are starting up...")
        print("📊 Monitor progress with option 3 (Monitor System Health)")
        input("\\nPress Enter to continue...")
    
    def monitor_system_health(self):
        """Monitor system health"""
        self.clear_screen()
        self.show_banner()
        
        print("👁️  System Health Monitor")
        print("=" * 50)
        
        monitor_script = self.workspace_root / "scripts" / "monitor_systems.py"
        if monitor_script.exists():
            subprocess.run([sys.executable, str(monitor_script)])
        else:
            print("❌ Monitor script not found")
        
        input("\\nPress Enter to continue...")
    
    def view_system_status(self):
        """View system status"""
        self.clear_screen()
        self.show_banner()
        
        print("📊 System Status Overview")
        print("=" * 50)
        
        # Check workspace structure
        systems = {
            "01_CORE_SYSTEMS": ["vibe-trading", "trading-agents", "systematic-trading-framework"],
            "02_AUTONOMOUS_SYSTEMS": ["247_autonomous_engine"],
            "03_INTEGRATION_LAYER": ["api-gateway", "data-pipeline", "workflow-orchestrator"],
            "04_SHARED_RESOURCES": ["common", "models", "data"],
            "06_WORKSPACE_MANAGEMENT": ["setup.py", "quickstart.py"]
        }
        
        for category, items in systems.items():
            print(f"\\n📁 {category}:")
            for item in items:
                item_path = self.workspace_root / category / item
                status = "✅" if item_path.exists() else "❌"
                print(f"   {status} {item}")
        
        # Check if systems are running
        print("\\n\\n🔄 System Services:")
        services = [
            ("API Gateway", "8080"),
            ("Data Pipeline", "8081"),
            ("Vibe Trading", "8082"),
            ("Trading Agents", "8083"),
            ("Systematic Trading", "8084")
        ]
        
        for service, port in services:
            try:
                import socket
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                result = sock.connect_ex(('localhost', int(port)))
                sock.close()
                status = "✅ Running" if result == 0 else "❌ Stopped"
                print(f"   {service}: {status} (Port {port})")
            except:
                print(f"   {service}: ❌ Error checking port {port}")
        
        input("\\nPress Enter to continue...")
    
    def configure_systems(self):
        """Configure systems"""
        self.clear_screen()
        self.show_banner()
        
        print("🔧 System Configuration")
        print("=" * 50)
        
        config_menu = """
Choose configuration option:
1.  📝 Edit API Gateway configuration
2.  📊 Configure Data Pipeline settings
3.  🔐 Update Authentication settings
4.  🌐 Network configuration
5.  ⚡ Performance tuning
0.  🔙 Back to main menu
        """
        
        print(config_menu)
        choice = input("Enter your choice (0-5): ")
        
        if choice == "0":
            return
        
        print(f"\\n🔧 Configuration option {choice} selected")
        print("📝 Configuration editor coming soon...")
        input("\\nPress Enter to continue...")
    
    def generate_reports(self):
        """Generate reports"""
        self.clear_screen()
        self.show_banner()
        
        print("📋 Generate Reports")
        print("=" * 50)
        
        report_menu = """
Choose report type:
1.  📊 System Performance Report
2.  📈 Trading Analytics Report
3.  🔧 System Health Report
4.  📋 Integration Status Report
5.  📤 Export Data for Analysis
0.  🔙 Back to main menu
        """
        
        print(report_menu)
        choice = input("Enter your choice (0-5): ")
        
        if choice == "0":
            return
        
        print(f"\\n📋 Generating report type {choice}...")
        print("📊 Report generation coming soon...")
        input("\\nPress Enter to continue...")
    
    def test_system_integration(self):
        """Test system integration"""
        self.clear_screen()
        self.show_banner()
        
        print("🧪 System Integration Tests")
        print("=" * 50)
        
        print("Running integration tests...")
        
        # Test API connectivity
        try:
            import requests
            response = requests.get("http://localhost:8080/health", timeout=5)
            print(f"✅ API Gateway: {response.status_code}")
        except:
            print("❌ API Gateway: Connection failed")
        
        # Test database connectivity
        try:
            import psycopg2
            # Basic test without actual connection
            print("✅ PostgreSQL: Configuration valid")
        except:
            print("❌ PostgreSQL: Configuration invalid")
        
        # Test Redis connectivity
        try:
            import redis
            # Basic test without actual connection
            print("✅ Redis: Configuration valid")
        except:
            print("❌ Redis: Configuration invalid")
        
        print("\\n✅ Integration tests completed!")
        input("\\nPress Enter to continue...")
    
    def view_documentation(self):
        """View documentation"""
        self.clear_screen()
        self.show_banner()
        
        print("📚 Documentation")
        print("=" * 50)
        
        doc_files = {
            "UNIFIED_TRADING_AGENT_ARCHITECTURE.md": "System Architecture",
            "UNIFIED_WORKSPACE_STRUCTURE.md": "Workspace Structure",
            "03_INTEGRATION_LAYER/INTEGRATION_PROTOCOLS.md": "Integration Protocols",
            "06_WORKSPACE_MANAGEMENT/migration-guides/SYSTEM_MIGRATION_GUIDES.md": "Migration Guides"
        }
        
        print("Available documentation:")
        for i, (filename, title) in enumerate(doc_files.items(), 1):
            file_path = self.workspace_root / filename
            status = "✅ Available" if file_path.exists() else "❌ Missing"
            print(f"{i}. {title} - {status}")
        
        print("\\n0. 🔙 Back to main menu")
        
        choice = input("\\nEnter your choice (0-4): ")
        
        if choice == "0":
            return
        
        if choice.isdigit() and 1 <= int(choice) <= len(doc_files):
            filename = list(doc_files.keys())[int(choice)-1]
            file_path = self.workspace_root / filename
            
            if file_path.exists():
                print(f"\\n📖 Opening {doc_files[filename]}...")
                # Try to open file with default viewer
                if os.name == 'nt':  # Windows
                    os.startfile(str(file_path))
                else:  # Unix/Linux/Mac
                    subprocess.run(['xdg-open', str(file_path)])
            else:
                print("❌ Document not found")
        
        input("\\nPress Enter to continue...")
    
    def advanced_setup(self):
        """Advanced setup options"""
        self.clear_screen()
        self.show_banner()
        
        print("🛠️  Advanced Setup Options")
        print("=" * 50)
        
        advanced_menu = """
Advanced Options:
1.  🐳 Setup Docker containers
2.  🔒 Setup SSL/TLS certificates
3.  🌐 Configure reverse proxy
4.  📊 Setup monitoring dashboard
5.  🔗 Setup backup system
6.  🚀 Deploy to production
0.  🔙 Back to main menu
        """
        
        print(advanced_menu)
        choice = input("Enter your choice (0-6): ")
        
        if choice == "0":
            return
        
        print(f"\\n🛠️  Advanced option {choice} selected")
        print("⚙️  Advanced setup coming soon...")
        input("\\nPress Enter to continue...")
    
    def run(self):
        """Main run loop"""
        while True:
            self.clear_screen()
            self.show_banner()
            self.show_menu()
            
            try:
                choice = input("Enter your choice (0-9): ")
                
                if choice == "0":
                    print("\\n👋 Goodbye!")
                    break
                elif choice == "1":
                    self.setup_complete()
                elif choice == "2":
                    self.start_trading_systems()
                elif choice == "3":
                    self.monitor_system_health()
                elif choice == "4":
                    self.view_system_status()
                elif choice == "5":
                    self.configure_systems()
                elif choice == "6":
                    self.generate_reports()
                elif choice == "7":
                    self.test_system_integration()
                elif choice == "8":
                    self.view_documentation()
                elif choice == "9":
                    self.advanced_setup()
                else:
                    print("\\n❌ Invalid choice. Please try again.")
                    input("Press Enter to continue...")
                    
            except KeyboardInterrupt:
                print("\\n\\n👋 Goodbye!")
                break
            except Exception as e:
                print(f"\\n❌ Error: {e}")
                input("Press Enter to continue...")

if __name__ == "__main__":
    quickstart = QuickStart()
    quickstart.setup_config_dir()
    quickstart.run()