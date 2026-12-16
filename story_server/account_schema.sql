BEGIN IMMEDIATE;
PRAGMA user_version = 1;

CREATE TABLE users (
    id TEXT PRIMARY KEY NOT NULL,
    login TEXT NOT NULL,
    login_key TEXT UNIQUE NOT NULL CHECK (login_key = lower(login)),
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','user')),
    status TEXT NOT NULL CHECK (status IN ('pending','active','disabled')),
    user_epoch INTEGER NOT NULL DEFAULT 1 CHECK (user_epoch > 0),
    created_at INTEGER NOT NULL
);
CREATE TABLE deployment (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    deployment_id TEXT UNIQUE NOT NULL,
    admin_id TEXT NOT NULL REFERENCES users(id),
    mode TEXT NOT NULL CHECK (mode IN ('single','multi')),
    auth_epoch INTEGER NOT NULL DEFAULT 1 CHECK (auth_epoch > 0)
);
CREATE TABLE passwords (
    user_id TEXT PRIMARY KEY NOT NULL REFERENCES users(id),
    encoded TEXT NOT NULL
);
CREATE TABLE credentials (
    id TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK (kind IN ('session','game','manage','author')),
    login_method TEXT NOT NULL CHECK (login_method IN ('local','password')),
    auth_epoch INTEGER NOT NULL,
    user_epoch INTEGER NOT NULL,
    label TEXT NOT NULL,
    digest TEXT UNIQUE NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    revoked_at INTEGER
);
CREATE INDEX owner_credentials ON credentials(user_id, kind);
CREATE INDEX session_expiry ON credentials(expires_at) WHERE kind='session';
CREATE TABLE activations (
    user_id TEXT NOT NULL REFERENCES users(id),
    digest TEXT UNIQUE NOT NULL,
    auth_epoch INTEGER NOT NULL,
    user_epoch INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    consumed_at INTEGER,
    revoked_at INTEGER
);
CREATE UNIQUE INDEX open_activation ON activations(user_id)
    WHERE consumed_at IS NULL AND revoked_at IS NULL;
CREATE TABLE confirmations (
    digest TEXT UNIQUE NOT NULL,
    deployment_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
    auth_epoch INTEGER NOT NULL,
    user_epoch INTEGER NOT NULL,
    operation TEXT NOT NULL,
    save_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    version TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX session_confirmations ON confirmations(session_id);
CREATE INDEX request_confirmations ON confirmations(user_id, save_id, request_id);
CREATE INDEX confirmation_expiry ON confirmations(expires_at);
CREATE TABLE preferences (
    user_id TEXT PRIMARY KEY NOT NULL REFERENCES users(id),
    version INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE audit (
    at INTEGER NOT NULL,
    actor_id TEXT,
    event TEXT NOT NULL,
    target_id TEXT,
    result TEXT NOT NULL
);
