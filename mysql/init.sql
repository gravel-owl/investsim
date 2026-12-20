CREATE DATABASE IF NOT EXISTS stock_db;
USE stock_db;

-- 1. 사용자 테이블
CREATE TABLE IF NOT EXISTS users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password VARCHAR(255) NOT NULL,
    money DECIMAL(15, 2) DEFAULT 10000000.00, -- 기본 자금 (원화)
    money_usd DECIMAL(15, 2) DEFAULT 0.00      -- 기본 자금 (달러)
);

-- 2. 보유 주식 테이블
CREATE TABLE IF NOT EXISTS holdings (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    company_name VARCHAR(100) NOT NULL,
    quantity INT DEFAULT 0,
    average_price DECIMAL(15, 2) DEFAULT 0.00,
    currency VARCHAR(5) DEFAULT 'KRW',
    FOREIGN KEY (user_id) REFERENCES users(id)
);

-- 3. 거래 로그 테이블
CREATE TABLE IF NOT EXISTS trade_logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    type VARCHAR(10) NOT NULL, 
    company_name VARCHAR(100) NOT NULL,
    quantity INT NOT NULL,
    price DECIMAL(15, 2) NOT NULL,
    total_price DECIMAL(15, 2) NOT NULL,
    currency VARCHAR(5) DEFAULT 'KRW',
    sim_date VARCHAR(20) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);

-- 4. 자산 변동 내역 테이블
CREATE TABLE IF NOT EXISTS asset_history (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    sim_date VARCHAR(20) NOT NULL,
    total_asset DECIMAL(15, 2) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);

FLUSH PRIVILEGES;