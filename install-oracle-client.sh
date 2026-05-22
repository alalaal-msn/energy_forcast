#!/bin/bash
# 安装 Oracle Instant Client

cd /tmp

# 下载 Oracle Instant Client
wget https://download.oracle.com/otn_software/linux/instantclient/215000/instantclient-basiclite-linux.x64-21.5.0.0.0.zip

# 解压
unzip -o instantclient-basiclite-linux.x64-21.5.0.0.0.zip

# 移动到系统目录
sudo mv instantclient_21_5 /opt/oracle

# 配置
echo /opt/oracle | sudo tee /etc/ld.so.conf.d/oracle.conf
sudo ldconfig

# 设置环境变量 (添加到 ~/.bashrc)
echo 'export LD_LIBRARY_PATH=/opt/oracle:$LD_LIBRARY_PATH' >> ~/.bashrc
echo 'export TNS_ADMIN=/opt/oracle' >> ~/.bashrc

# 安装 Python Oracle 库
pip install --break-system-packages oracledb

# 测试连接
python3 -c "
import oracledb
oracledb.init_oracle_client(lib_dir='/opt/oracle')
conn = oracledb.connect(user='qx', password='111111', dsn='192.168.1.102:1521/orcl')
print('Oracle 连接成功!')
conn.close()
"

echo "安装完成!"
