#!/usr/bin/env python3
"""
Basic import test for Trading Agents System
Tests basic functionality without external dependencies
"""

import sys
import os
from pathlib import Path

def test_basic_imports():
    """Test basic imports without external dependencies"""
    print("Testing basic imports...")
    
    results = {
        'success': [],
        'failed': []
    }
    
    # Test core utilities
    try:
        # Add paths to system path
        current_dir = Path.cwd()
        shared_resources = current_dir / '04_SHARED_RESOURCES'
        integration_layer = current_dir / '03_INTEGRATION_LAYER'
        
        if shared_resources.exists():
            sys.path.insert(0, str(shared_resources))
        if integration_layer.exists():
            sys.path.insert(0, str(integration_layer))
        
        print(f"Added to path: {shared_resources}")
        print(f"Added to path: {integration_layer}")
        
        # Test trading utils
        from common.trading_utils import (
            TradingEngine, MarketData, TradeType, SignalType,
            TradeExecution, PerformanceMetrics, RiskManager
        )
        results['success'].append('Core trading utilities')
        print("✓ Core trading utilities imported successfully")
        
        # Test logger config
        from monitoring.logger_config import setup_trading_logging, get_default_logging_config
        results['success'].append('Logging system')
        print("✓ Logging system imported successfully")
        
        # Test health monitor
        from monitoring.health_monitor import SystemHealthMonitor, get_default_health_config
        results['success'].append('Health monitor')
        print("✓ Health monitor imported successfully")
        
        # Test metrics collector
        from monitoring.metrics_collector import MetricsCollector, get_default_metrics_config
        results['success'].append('Metrics collector')
        print("✓ Metrics collector imported successfully")
        
        # Test alert manager
        from monitoring.alert_manager import AlertManager, get_default_alert_config
        results['success'].append('Alert manager')
        print("✓ Alert manager imported successfully")
        
        # Test API gateway
        from api_gateway.api_server import TradingAPIGateway
        results['success'].append('API gateway')
        print("✓ API gateway imported successfully")
        
        # Test data pipeline
        from data_pipeline.data_pipeline import DataPipeline
        results['success'].append('Data pipeline')
        print("✓ Data pipeline imported successfully")
        
        # Test workflow orchestrator
        from workflow_orchestrator.workflow_engine import WorkflowEngine
        results['success'].append('Workflow orchestrator')
        print("✓ Workflow orchestrator imported successfully")
        
        # Test mobile automation
        from mobile_automation.mobile_automation import MobileAutomationManager
        results['success'].append('Mobile automation')
        print("✓ Mobile automation imported successfully")
        
    except ImportError as e:
        print(f"Import error: {e}")
        import traceback
        traceback.print_exc()
        
        # Test each component individually
        components = [
            ('common.trading_utils', 'Trading Engine'),
            ('monitoring.logger_config', 'Logging System'),
            ('monitoring.health_monitor', 'Health Monitor'),
            ('monitoring.metrics_collector', 'Metrics Collector'),
            ('monitoring.alert_manager', 'Alert Manager'),
            ('api_gateway.api_server', 'API Gateway'),
            ('data_pipeline.data_pipeline', 'Data Pipeline'),
            ('workflow_orchestrator.workflow_engine', 'Workflow Orchestrator'),
            ('mobile_automation.mobile_automation', 'Mobile Automation')
        ]
        
        for module_name, display_name in components:
            try:
                __import__(module_name)
                results['success'].append(display_name)
                print(f"✓ {display_name} imported successfully")
            except ImportError as e:
                results['failed'].append((display_name, str(e)))
                print(f"✗ {display_name} import failed: {e}")
    
    print(f"\nImport Results:")
    print(f"Successfully imported: {len(results['success'])}")
    print(f"Failed to import: {len(results['failed'])}")
    
    if results['success']:
        print(f"\n✅ SUCCESSFUL IMPORTS:")
        for item in results['success']:
            print(f"  - {item}")
    
    if results['failed']:
        print(f"\n❌ FAILED IMPORTS:")
        for item, error in results['failed']:
            print(f"  - {item}: {error}")
    
    return len(results['failed']) == 0

def test_basic_functionality():
    """Test basic functionality without external dependencies"""
    print("\nTesting basic functionality...")
    
    try:
        # Test market data creation
        from common.trading_utils import MarketData, TradeType
        
        # Create sample market data
        market_data = MarketData(
            symbol="AAPL",
            timestamp="2024-01-01T10:00:00",
            open=150.0,
            high=155.0,
            low=148.0,
            close=152.0,
            volume=10000
        )
        
        print(f"✓ Market data created: {market_data.symbol}")
        
        # Test trade execution
        from common.trading_utils import TradeExecution
        
        trade = TradeExecution(
            trade_id="TEST001",
            symbol="AAPL",
            action=TradeType.BUY,
            quantity=100,
            price=150.0,
            timestamp="2024-01-01T10:00:00",
            strategy="test"
        )
        
        print(f"✓ Trade execution created: {trade.trade_id}")
        
        # Test risk manager without Redis
        from common.trading_utils import RiskManager
        
        risk_config = {
            'max_position_size': 100000,
            'max_drawdown': 0.15,
            'stop_loss_pct': 0.02
        }
        
        risk_manager = RiskManager(risk_config)
        
        # Test trade validation
        portfolio = {'cash': 50000, 'AAPL': 0}
        is_valid = risk_manager.validate_trade(trade, portfolio)
        
        print(f"✓ Risk validation result: {is_valid}")
        
        return True
        
    except Exception as e:
        print(f"✗ Basic functionality test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_configuration():
    """Test configuration loading"""
    print("\nTesting configuration...")
    
    try:
        # Test logging config
        from monitoring.logger_config import get_default_logging_config
        log_config = get_default_logging_config()
        print(f"✓ Default logging config loaded: {len(log_config)} settings")
        
        # Test health config
        from monitoring.health_monitor import get_default_health_config
        health_config = get_default_health_config()
        print(f"✓ Default health config loaded: {len(health_config)} settings")
        
        # Test metrics config
        from monitoring.metrics_collector import get_default_metrics_config
        metrics_config = get_default_metrics_config()
        print(f"✓ Default metrics config loaded: {len(metrics_config)} settings")
        
        # Test alert config
        from monitoring.alert_manager import get_default_alert_config
        alert_config = get_default_alert_config()
        print(f"✓ Default alert config loaded: {len(alert_config)} sections")
        
        return True
        
    except Exception as e:
        print(f"✗ Configuration test failed: {e}")
        return False

def main():
    """Main test function"""
    print("=" * 60)
    print("TRADING AGENTS SYSTEM - BASIC IMPORT TEST")
    print("=" * 60)
    
    results = {
        'imports': False,
        'functionality': False,
        'configuration': False
    }
    
    # Run tests
    results['imports'] = test_basic_imports()
    results['functionality'] = test_basic_functionality()
    results['configuration'] = test_configuration()
    
    # Summary
    print("\n" + "=" * 60)
    print("TEST SUMMARY")
    print("=" * 60)
    print(f"Import Tests: {'✅ PASS' if results['imports'] else '❌ FAIL'}")
    print(f"Functionality Tests: {'✅ PASS' if results['functionality'] else '❌ FAIL'}")
    print(f"Configuration Tests: {'✅ PASS' if results['configuration'] else '❌ FAIL'}")
    
    passed = sum(results.values())
    total = len(results)
    
    print(f"\nOverall: {passed}/{total} test suites passed")
    
    if passed == total:
        print("🎉 All basic tests passed!")
        return 0
    else:
        print("⚠️  Some tests failed. Check the output above for details.")
        return 1

if __name__ == "__main__":
    sys.exit(main())