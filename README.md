# InvestSim

과거 실제 주가로 투자를 연습하는 **모의 주식 투자 서비스**입니다. 가상 자금 1,000만 원으로 시작해 하루씩, 또는 원하는 날짜까지 시간을 넘기며 한국·미국 주식을 사고팝니다.

인증 서버(Node.js)와 거래 서버(Python)를 나누고, Docker Compose로 컨테이너 7개를 묶은 개인 프로젝트입니다.

![대시보드](docs/images/dashboard.jpg)

| 포트폴리오 | 종목 차트 |
|---|---|
| ![자산 구성과 보유 주식](docs/images/portfolio.jpg) | ![삼성전자 캔들 차트](docs/images/chart.jpg) |

## 주요 기능

- **시간 이동:** 하루 넘기기, 여러 날 건너뛰기, 특정 날짜로 이동
- **매매:** 한국 5종목, 미국 4종목을 원화와 달러로 매수·매도
- **환전:** 그날의 실제 환율로 원화와 달러 교환
- **배당:** 보유한 종목의 배당일이 되면 현금 지급
- **기록:** 캔들 차트, 자산 구성, 자산 추이, 거래 내역

주가, 환율, 배당은 Yahoo Finance의 2020년 이후 데이터입니다. 종가는 실제 값이고, 캔들의 고가와 저가는 화면 표시를 위해 만든 값입니다.

## 구조

```mermaid
flowchart LR
    B["브라우저"] --> P["Nginx<br/>리버스 프록시"]
    P -->|"/"| F["프론트엔드<br/>정적 파일"]
    P -->|"/auth"| A["인증 서버<br/>Node.js · Express"]
    P -->|"/trade"| T["거래 서버<br/>Python · Flask"]
    A --> D[("MariaDB")]
    T --> D
    A -->|"세션 저장"| R[("Redis")]
    T -->|"세션 확인 · 주가 캐시"| R
    R -->|"복제"| RS[("Redis 복제본")]
```

| 영역 | 기술 |
|---|---|
| 인증 서버 | Node.js 18, Express, express-session, bcrypt |
| 거래 서버 | Python 3.9, Flask, PyMySQL, yfinance, pandas |
| 저장소 | MariaDB 10.6, Redis(복제 구성) |
| 프론트엔드 | HTML, jQuery, Bootstrap 5, ApexCharts |
| 인프라 | Docker Compose, Nginx |

설계 원본은 [시스템 구성도](docs/system-diagram.excalidraw)와 [시퀀스 다이어그램](docs/sequence-diagram.excalidraw)에 있으며 [Excalidraw](https://excalidraw.com)에서 열 수 있습니다.

## 풀었던 문제

### 1. 서로 다른 언어의 서버가 로그인 상태를 공유해야 했다

로그인은 Node.js 서버가 처리하지만 매매는 Python 서버가 처리합니다. 인증 서버가 세션을 Redis에 저장하고, 거래 서버는 쿠키의 세션 ID로 같은 세션을 읽습니다. 거래 서버에 로그인 기능을 따로 만들지 않아도 됩니다.

### 2. 동시에 주문하면 잔액이 마이너스가 될 수 있었다

잔액을 조회한 뒤 차감하면, 두 요청이 같은 잔액을 보고 모두 통과할 수 있습니다. 검사와 차감을 조건부 `UPDATE` 한 문장으로 합쳐 DB가 한 번에 처리하게 했습니다. 매도 수량과 환전도 같은 방식입니다.

```sql
UPDATE users SET money = money - ? WHERE id = ? AND money >= ?
```

### 3. 매수와 매도가 서로를 기다리며 멈출 수 있었다

매수는 사용자, 보유 주식 순서로 잠그는데 매도는 반대 순서라 데드락이 날 수 있습니다. 매도도 사용자 행을 먼저 잠그도록 순서를 맞췄습니다.

### 4. 브라우저가 보낸 가격을 믿을 수 없다

요청의 가격을 1원으로 바꿔 보내도 서버는 무시하고 자신이 가진 시세로 계산합니다. 0 이하이거나 소수인 수량은 거절합니다.

## 동시성 테스트

실행 중인 서버에 실제 요청을 보내 확인합니다. 아래는 2026년 12월 20일 로컬 실행 결과입니다.

| 상황 | 결과 |
|---|---|
| 살 수 있는 횟수보다 30건 많은 53건 동시 매수 | 23건 성공, 30건 거절, 잔액 오차 0원 |
| 팔 수 있는 횟수보다 30건 많은 53건 동시 매도 | 23건 성공, 30건 거절, 수량 오차 0주 |
| 한 사용자가 매수·매도 120건 동시 요청 | 모두 성공, 데드락 0건 |
| 신규 사용자 30명 동시 첫 매수 | 모두 성공, 데드락 0건 |

```bash
pip install requests
python3 trade-server/test_concurrency.py --base-url http://localhost
```

## 실행

```bash
git clone https://github.com/gravel-owl/investsim.git
cd investsim
cp .env.example .env   # DB_PASSWORD와 SESSION_SECRET을 채웁니다
docker compose up -d --build
```

http://localhost 에서 회원가입한 뒤 시작합니다. 처음 실행할 때는 주가를 내려받으므로 인터넷 연결이 필요하고, 거래 서버가 준비될 때까지 잠시 걸립니다.

## 한계

- 거래 서버는 세션 ID로 Redis를 조회할 뿐 쿠키 서명은 검증하지 않습니다.
- Redis 복제본은 데이터 복제만 합니다. 원본이 멈췄을 때 자동으로 전환되지 않습니다.
- 거래 서버는 Flask 개발 서버로 실행되고 HTTPS 설정이 없습니다. 로컬 실행용이며 그대로 외부에 공개하면 안 됩니다.
