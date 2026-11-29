-- 借展单与纸铰折数额度
ALTER TABLE screen_editions ADD COLUMN loan_serial integer NOT NULL DEFAULT 0;

-- 每个纸族（construction）的停折线：重建峰力跌破该力值即达寿终折数
CREATE TABLE fold_stop_lines (
    construction text PRIMARY KEY CHECK (construction IN ('washi','mulberry')),
    stop_force real NOT NULL CHECK (stop_force > 0 AND stop_force <= 40),
    updated_by bigint REFERENCES users(id),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE loan_orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    accession text NOT NULL,
    edition_id bigint NOT NULL REFERENCES screen_editions(id),
    planned_folds integer NOT NULL CHECK (planned_folds > 0),
    status text NOT NULL CHECK (status IN ('reserved','deferred','loaned','returned')),
    idempotency_key text NOT NULL UNIQUE,
    decision_note text NOT NULL DEFAULT '',
    created_by bigint NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX loan_orders_edition_idx ON loan_orders(edition_id);
CREATE INDEX loan_orders_open_idx ON loan_orders(accession)
    WHERE status IN ('reserved','deferred','loaned');

-- 每个纸铰（版次 × 侧）的折数台账：预留与实折两条流水
CREATE TABLE hinge_fold_ledger (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    edition_id bigint NOT NULL REFERENCES screen_editions(id),
    side text NOT NULL CHECK (side IN ('left','right')),
    loan_order_id bigint NOT NULL REFERENCES loan_orders(id) ON DELETE CASCADE,
    entry_type text NOT NULL CHECK (entry_type IN ('reserve','settle')),
    folds integer NOT NULL CHECK (folds >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (loan_order_id, side, entry_type)
);
CREATE INDEX hinge_fold_ledger_hinge_idx ON hinge_fold_ledger(edition_id, side);

-- 换侧携带的容量口径：新铰尚无实测试条时沿用旧铰的同基谱估算结果；
-- 新铰一旦登记试条并完成重建，快照即失效，重新按实测估算。
CREATE TABLE hinge_capacity_snapshots (
    edition_id bigint NOT NULL REFERENCES screen_editions(id),
    side text NOT NULL CHECK (side IN ('left','right')),
    source_edition_id bigint NOT NULL REFERENCES screen_editions(id),
    total_allowed_folds integer NOT NULL CHECK (total_allowed_folds >= 0),
    measured_folds integer NOT NULL CHECK (measured_folds >= 0),
    carried_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (edition_id, side)
);

-- 归还结算（按侧幂等：同一借展单同一侧只结算一次；幂等键标识整次请求，可覆盖两侧）
CREATE TABLE loan_returns (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    loan_order_id bigint NOT NULL REFERENCES loan_orders(id),
    side text NOT NULL CHECK (side IN ('left','right')),
    actual_folds integer NOT NULL CHECK (actual_folds >= 0),
    idempotency_key text NOT NULL,
    note text NOT NULL DEFAULT '',
    settled_by bigint NOT NULL REFERENCES users(id),
    settled_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (loan_order_id, side),
    UNIQUE (idempotency_key, side)
);
