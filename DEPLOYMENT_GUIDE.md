# HƯỚNG DẪN TRIỂN KHAI HỆ THỐNG TRADING AGENTS

**Ngày:** 18 tháng 10 năm 2026  
**Phiên bản:** 1.0  

---

## 🚀 MỤC LỤC

1. [Yêu cầu hệ thống](#yêu-cầu-hệ-thống)
2. [Cài đặt môi trường](#cài-đặt-môi-trường)
3. [Cấu hình hệ thống](#cấu-hình-hệ-thống)
4. [Triển khai thành phần](#triển-khai-thành-phần)
5. [Kiểm thử hệ thống](#kiểm-thử-hệ-thống)
6. [Vận hành và giám sát](#vận-hành-và-giám-sát)
7. [Xử lý sự cố](#xử-lý-sự-cố)
8. [Tối ưu hiệu năng](#tối-ưu-hiệu-năng)

---

## 🖥️ YÊU CẦU HỆ THỐNG

### Phần cứng tối thiểu
- **CPU**: 4 cores (8 threads recommended)
- **RAM**: 16 GB (32 GB recommended)
- **Storage**: 500 GB SSD
- **Network**: High-speed internet (100 Mbps+)

### Phần mềm yêu cầu
- **OS**: Ubuntu 20.04 LTS / CentOS 8 / Windows Server 2019
- **Python**: 3.9+ (Python 3.11 recommended)
- **Redis**: 6.2+
- **PostgreSQL**: 13+
- **Docker**: 20.10+ (khuyến nghị)

### Network Requirements
- **Inbound Ports**: 80 (HTTP), 443 (HTTPS), 6379 (Redis)
- **Outbound Ports**: 443 (API calls), 3306 (Database)
- **Firewall**: Allow traffic to specified ports

---

## 🛠️ CÀI ĐẶT MÔI TRƯỜNG

### Bước 1: Chuẩn bị hệ thống
```bash
# Cập nhật hệ thống
sudo apt update && sudo apt upgrade -y

# Cài đặt Python và pip
sudo apt install python3 python3-pip python3-venv -y

# Cài đặt Docker (Ubuntu)
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo apt-key add -
sudo add-apt-repository "deb [arch=amd64] https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable"
sudo apt update && sudo apt install docker-ce docker-ce-cli containerd.io -y

# Cài đặt Docker Compose
sudo curl -L "https://github.com/docker/compose/releases/download/1.29.2/docker-compose-$(uname -s)-$(uname -m)" -o /usr/local/bin/docker-compose
sudo chmod +x /usr/local/bin/docker-compose
```

### Bước 2: Clone và thiết lập repository
```bash
# Clone repository
git clone https://github.com/your-org/trading-agents.git
cd trading-agents

# Tạo virtual environment
python3 -m venv venv
source venv/bin/activate  # Linux/Mac
# hoặc venv\Scripts\activate  # Windows

# Cài đặt dependencies
pip install -r requirements.txt
```

### Bước 3: Cài đặt dịch vụ hệ thống
```bash
# Cài đặt Redis
sudo apt install redis-server -y
sudo systemctl start redis-server
sudo systemctl enable redis-server

# Cài đặt PostgreSQL
sudo apt install postgresql postgresql-contrib -y
sudo systemctl start postgresql
sudo systemctl enable postgresql

# Tạo database và user
sudo -u postgres createdb trading_agents
sudo -u postgres createuser trading_user
sudo -u postgres psql -c "ALTER USER trading_user PASSWORD 'your_password';"
```

---

## ⚙️ CẤU HÌNH HỆ THỐNG

### Cấu hình Redis
```bash
# Sửa file cấu hình Redis
sudo nano /etc/redis/redis.conf

# Thêm các dòng sau
maxmemory 4gb
maxmemory-policy allkeys-lru
save 900 1
save 300 10
save 60 10000

# Khởi động lại Redis
sudo systemctl restart redis-server
```

### Cấu hình PostgreSQL
```bash
# Kết nối đến PostgreSQL
sudo -u postgres psql -d trading_agents

# Tạo bảng cần thiết
CREATE TABLE trades (
    id SERIAL PRIMARY KEY,
    symbol VARCHAR(20) NOT NULL,
    action VARCHAR(10) NOT NULL,
    quantity INTEGER NOT NULL,
    price DECIMAL(10,2) NOT NULL,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE performance_metrics (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    win_rate DECIMAL(5,4),
    profit_factor DECIMAL(10,4),
    sharpe_ratio DECIMAL(10,4),
    total_pnl DECIMAL(15,2)
);
```

### Cấu hình hệ thống
```bash
# Tạo file cấu hình .env
cat > .env << EOF
# Database Configuration
DB_HOST=localhost
DB_PORT=5432
DB_NAME=trading_agents
DB_USER=trading_user
DB_PASSWORD=your_password

# Redis Configuration
REDIS_HOST=localhost
REDIS_PORT=6379
REDIS_DB=0

# API Gateway Configuration
API_HOST=0.0.0.0
API_PORT=5000
API_SECRET_KEY=your-secret-key-here

# Logging Configuration
LOG_LEVEL=INFO
LOG_DIR=/var/log/trading-agents

# Monitoring Configuration
HEALTH_CHECK_INTERVAL=60
METRICS_RETENTION_DAYS=30
ALERT_EMAIL=admin@example.com

# Trading Configuration
INITIAL_CAPITAL=100000
MAX_POSITION_SIZE=10000
MAX_DRAWDOWN=0.15
STOP_LOSS_PCT=0.02
EOF
```

---

## 🔧 TRIỂN KHAI THÀNH PHẦN

### Triển khai API Gateway
```bash
# Bước 1: Cấu hình API Gateway
cd 03_INTEGRATION_LAYER/api-gateway
cp config.example.py config.py
nano config.py  # Sửa các thông tin cấu hình

# Bước 2: Khởi động API Gateway
python api_server.py

# Bước 3: Kiểm tra hoạt động
curl http://localhost:5000/health
```

### Triển khai Data Pipeline
```bash
# Bước 1: Cấu hình Data Pipeline
cd ../data-pipeline
cp config.example.py config.py
nano config.py  # Sửa các thông tin cấu hình

# Bước 2: Khởi động Data Pipeline
python data_pipeline.py

# Bước 3: Kiểm tra hoạt động
curl http://localhost:5001/api/pipeline/health
```

### Triển khai Workflow Orchestrator
```bash
# Bước 1: Cấu hình Workflow Orchestrator
cd ../workflow-orchestrator
cp config.example.py config.py
nano config.py  # Sửa các thông tin cấu hình

# Bước 2: Khởi động Workflow Orchestrator
python workflow_engine.py

# Bước 3: Kiểm tra hoạt động
curl http://localhost:5002/api/workflows/health
```

### Triển khai Mobile Automation
```bash
# Bước 1: Cấu hình Mobile Automation
cd ../mobile-automation
cp config.example.py config.py
nano config.py  # Sửa các thông tin cấu hình

# Bước 2: Khởi động Mobile Automation
python mobile_automation.py

# Bước 3: Kiểm tra hoạt động
curl http://localhost:5003/api/mobile/health
```

---

## 🧪 KIỂM THỬ HỆ THỐNG

### Kiểm tra cơ bản
```bash
# Chạy test cơ bản
python scripts/test_basic_imports.py

# Chạy test toàn hệ thống
python scripts/system_test.py

# Kiểm tra các endpoints API
curl http://localhost:5000/health
curl http://localhost:5000/api/trading/signals
curl http://localhost:5000/api/trading/portfolio
```

### Test Load
```bash
# Sử dụng Apache Bench để test load
sudo apt install apache2-utils -y

# Test API Gateway
ab -n 1000 -c 10 http://localhost:5000/health

# Test performance
ab -n 1000 -c 100 http://localhost:5000/api/trading/signals
```

### Test Health Monitoring
```bash
# Kiểm tra health monitoring
curl http://localhost:5000/monitoring/health

# Kiểm tra metrics
curl http://localhost:5000/monitoring/metrics

# Kiểm tra alerts
curl http://localhost:5000/monitoring/alerts
```

---

## 📊 VẬN HÀNH VÀ GIÁM SÁT

### Systemd Services
```bash
# Tạo service cho API Gateway
sudo tee /etc/systemd/system/api-gateway.service > /dev/null << EOF
[Unit]
Description=Trading Agents API Gateway
After=network.target

[Service]
Type=simple
User=trading_user
WorkingDirectory=/path/to/trading-agents/03_INTEGRATION_LAYER/api-gateway
Environment=PYTHONPATH=/path/to/trading-agents
ExecStart=/path/to/trading-agents/venv/bin/python api_server.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

# Tạo service cho Data Pipeline
sudo tee /etc/systemd/system/data-pipeline.service > /dev/null << EOF
[Unit]
Description=Trading Agents Data Pipeline
After=network.target api-gateway.service

[Service]
Type=simple
User=trading_user
WorkingDirectory=/path/to/trading-agents/03_INTEGRATION_LAYER/data-pipeline
Environment=PYTHONPATH=/path/to/trading-agents
ExecStart=/path/to/trading-agents/venv/bin/python data_pipeline.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

# Khởi động dịch vụ
sudo systemctl daemon-reload
sudo systemctl enable api-gateway
sudo systemctl enable data-pipeline
sudo systemctl start api-gateway
sudo systemctl start data-pipeline
```

### Logging
```bash
# Xem logs
journalctl -u api-gateway -f
journalctl -u data-pipeline -f

# Xem logs theo thời gian
journalctl -u api-gateway --since "2023-01-01"

# Lưu logs vào file
journalctl -u api-gateway > /var/log/trading-agents/api-gateway.log
```

### Monitoring Dashboard
```bash
# Truy cập monitoring dashboard
curl http://localhost:5000/monitoring/dashboard

# Xem health status
curl http://localhost:5000/monitoring/health

# Xem metrics
curl http://localhost:5000/monitoring/metrics

# Xem alerts
curl http://localhost:5000/monitoring/alerts
```

---

## 🔧 XỬ LÝ SỰ CỐ

### API Gateway Issues
```bash
# Kiểm tra status
sudo systemctl status api-gateway

# Restart service
sudo systemctl restart api-gateway

# Check logs
journalctl -u api-gateway --since "1 hour ago"

# Debug mode
python api_server.py --debug
```

### Data Pipeline Issues
```bash
# Kiểm tra pipeline status
curl http://localhost:5001/api/pipeline/status

# Restart pipeline
sudo systemctl restart data-pipeline

# Check Redis connection
redis-cli ping

# Check data flow
curl http://localhost:5001/api/pipeline/metrics
```

### Database Issues
```bash
# Check PostgreSQL status
sudo systemctl status postgresql

# Connect to database
sudo -u postgres psql trading_agents

# Check tables
\dt

# Check recent logs
sudo tail -n 100 /var/log/postgresql/postgresql-13-main.log
```

### Performance Issues
```bash
# Check system resources
htop
df -h
free -h

# Check database performance
sudo -u postgres psql trading_agents -c "SELECT * FROM pg_stat_activity;"

# Check Redis memory usage
redis-cli info memory
```

---

## ⚡ TỐI ƯU HIỆU NĂNG

### Database Optimization
```sql
-- Tạo indexes
CREATE INDEX idx_trades_symbol ON trades(symbol);
CREATE INDEX idx_trades_timestamp ON trades(timestamp);

-- Tạo view
CREATE VIEW recent_trades AS
SELECT * FROM trades
WHERE timestamp > NOW() - INTERVAL '24 hours';

-- Tạo partition
CREATE TABLE trades_2023 PARTITION OF trades
FOR VALUES FROM ('2023-01-01') TO ('2024-01-01');
```

### Redis Optimization
```bash
# Tweak Redis configuration
maxmemory 8gb
maxmemory-policy volatile-lru
save 900 1
save 300 10
save 60 10000

# Enable persistence
appendonly yes
appendfilename "appendonly.aof"
appendfsync everysec
```

### API Optimization
```python
# Enable caching in API Gateway
@app.route('/api/trading/portfolio', methods=['GET'])
@cache.cached(timeout=300)  # Cache for 5 minutes
def get_portfolio():
    return get_portfolio_data()

# Implement rate limiting
@app.route('/api/trading/signals', methods=['POST'])
@limiter.limit("100 per minute")
def generate_signals():
    return generate_trading_signals()
```

### Load Balancing
```yaml
# docker-compose.yml
version: '3.8'
services:
  api-gateway:
    image: trading-agents/api-gateway
    ports:
      - "5000:5000"
    environment:
      - GUNICORN_WORKERS=4
      - GUNICORN_THREADS=2
  
  load-balancer:
    image: nginx:alpine
    ports:
      - "80:80"
    volumes:
      - ./nginx.conf:/etc/nginx/nginx.conf
```

---

## 🔄 CẬP NHẬT HỆ THỐNG

### Backup Strategy
```bash
# Database backup
sudo -u postgres pg_dump trading_agents > backup_$(date +%Y%m%d).sql

# Redis backup
redis-cli BGSAVE
cp /var/lib/redis/dump.rdb /backup/redis_$(date +%Y%m%d).rdb

# Configuration backup
tar -czf config_backup_$(date +%Y%m%d).tar.gz \
  /etc/redis/redis.conf \
  /etc/postgresql/13/main/postgresql.conf \
  /etc/systemd/system/trading-agents*.service
```

### Update Procedure
```bash
# Stop services
sudo systemctl stop api-gateway
sudo systemctl stop data-pipeline
sudo systemctl stop workflow-orchestrator
sudo systemctl stop mobile-automation

# Update code
git pull origin main

# Install dependencies
pip install -r requirements.txt

# Update database
python manage.py migrate

# Restart services
sudo systemctl start api-gateway
sudo systemctl start data-pipeline
sudo systemctl start workflow-orchestrator
sudo systemctl start mobile-automation

# Check health
curl http://localhost:5000/health
```

---

## 📋 CHECKLIST TRIỂN KHAI

### Pre-Deployment Checklist
- [ ] Hệ thống đáp ứng yêu cầu phần cứng
- [ ] Dependencies đã được cài đặt
- [ ] Cấu hình đã được thiết lập
- [ ] Database đã được khởi tạo
- [ ] Redis đã được cấu hình
- [ ] SSL certificates đã được cài đặt

### Post-Deployment Checklist
- [ ] All services are running
- [ ] Health checks pass
- [ ] API endpoints respond correctly
- [ ] Database connections work
- [ ] Redis connections work
- [ ] Monitoring is active
- [ ] Logs are being collected

### Production Checklist
- [ ] Load testing completed
- [ ] Security audit performed
- [ ] Documentation updated
- [ ] Backup procedures tested
- [ ] Monitoring alerts configured
- [ ] Team training completed

---

## 📞 HỖ TRỢ

### Contact Information
- **Email**: support@trading-agents.com
- **Phone**: +1 (555) 123-4567
- **Slack**: trading-agents-support.slack.com
- **Discord**: trading-agents.discord.gg

### Support Hours
- **Monday - Friday**: 9:00 AM - 6:00 PM EST
- **Saturday**: 10:00 AM - 4:00 PM EST
- **Sunday**: Emergency support only

### Documentation
- [API Documentation](./docs/api.md)
- [Configuration Guide](./docs/configuration.md)
- [Troubleshooting Guide](./docs/troubleshooting.md)
- [Best Practices](./docs/best-practices.md)

---

*Generated by ZCode Trading Agents System*