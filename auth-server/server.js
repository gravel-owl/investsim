const express = require('express');
const session = require('express-session');
const RedisStore = require('connect-redis').default;
const { createClient } = require('redis');
const mysql = require('mysql2/promise');
const bcrypt = require('bcryptjs');

const app = express();
app.use(express.json());

// 환경 변수 로드
const { DB_HOST, DB_USER, DB_PASSWORD, DB_NAME, REDIS_HOST, REDIS_PORT, SESSION_SECRET } = process.env;

// 세션 키가 없으면 알려진 기본값으로 서명하지 않고 기동을 멈춘다
if (!SESSION_SECRET) throw new Error('SESSION_SECRET 환경 변수가 필요합니다.');

// Redis 클라이언트 설정
const redisClient = createClient({
    url: `redis://${REDIS_HOST}:${REDIS_PORT}`
});
redisClient.connect().catch(console.error);

// DB 커넥션 풀 설정
const pool = mysql.createPool({
    host: DB_HOST,
    user: DB_USER,
    password: DB_PASSWORD,
    database: DB_NAME,
    waitForConnections: true,
    connectionLimit: 10,
    queueLimit: 0
});

// 시작 시 DB 연결 확인
pool.getConnection()
    .then(conn => {
        console.log("✅ DB Connection Pool Ready!");
        conn.release();
    })
    .catch(err => {
        console.error("❌ DB Connection Failed:", err);
    });

// 세션 미들웨어 설정
app.use(session({
    store: new RedisStore({ client: redisClient }),
    secret: SESSION_SECRET,
    resave: false,
    saveUninitialized: false,
    name: 'stock_sid',
    cookie: { secure: false, httpOnly: true, maxAge: 1000 * 60 * 30 }
}));

// 회원가입 API
app.post('/auth/register', async (req, res) => {
    const { username, password } = req.body;
    if (!username || !password) return res.status(400).json({ message: "아이디와 비밀번호를 입력해주세요." });

    try {
        const conn = await pool.getConnection();
        try {
            const [existing] = await conn.execute('SELECT id FROM users WHERE username = ?', [username]);
            if (existing.length > 0) return res.status(409).json({ message: "이미 존재하는 아이디입니다." });

            const hashedPassword = await bcrypt.hash(password, 10);
            await conn.execute('INSERT INTO users (username, password, money) VALUES (?, ?, ?)', 
                [username, hashedPassword, 10000000]);
            
            res.json({ success: true, message: "회원가입이 완료되었습니다. 로그인해주세요." });
        } finally {
            conn.release();
        }
    } catch (err) {
        console.error(err);
        res.status(500).json({ message: "서버 오류가 발생했습니다." });
    }
});

// 로그인 API
app.post('/auth/login', async (req, res) => {
    const { username, password } = req.body;
    try {
        const conn = await pool.getConnection();
        try {
            const [rows] = await conn.execute('SELECT * FROM users WHERE username = ?', [username]);
            if (rows.length > 0) {
                const user = rows[0];
                const isMatch = await bcrypt.compare(password, user.password);
                if (isMatch) {
                    req.session.user = { id: user.id, username: user.username };
                    return res.json({ success: true });
                }
            }
            res.status(401).json({ message: "로그인 정보가 올바르지 않습니다." });
        } finally {
            conn.release();
        }
    } catch (err) {
        console.error(err);
        res.status(500).json({ message: "DB 오류" });
    }
});

// 사용자 정보 조회 API
app.get('/auth/me', async (req, res) => {
    if (!req.session.user) return res.status(401).json({ loggedIn: false });
    
    try {
        const conn = await pool.getConnection();
        try {
            const [rows] = await conn.execute('SELECT money, money_usd FROM users WHERE id = ?', [req.session.user.id]);
            res.json({ 
                loggedIn: true, 
                username: req.session.user.username,
                money: rows[0].money,
                money_usd: rows[0].money_usd
            });
        } finally {
            conn.release();
        }
    } catch (err) {
        res.status(500).json({ error: 'DB Error' });
    }
});

// 로그아웃 API
app.post('/auth/logout', (req, res) => {
    req.session.destroy(() => res.json({ success: true }));
});

app.listen(3000, () => console.log('Auth Server running on port 3000'));