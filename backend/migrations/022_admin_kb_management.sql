CREATE TABLE IF NOT EXISTS kb_trusted_sources (
    source_id VARCHAR(64) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    domain VARCHAR(255) NOT NULL UNIQUE,
    source_type ENUM('government','association','filing','research') NOT NULL,
    feed_url VARCHAR(1024) NULL,
    default_industries_json JSON NOT NULL,
    default_regions_json JSON NOT NULL,
    enabled TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS kb_candidates (
    candidate_id VARCHAR(64) PRIMARY KEY,
    title VARCHAR(512) NOT NULL,
    publisher VARCHAR(255) NOT NULL,
    published_at DATE NOT NULL,
    source_url VARCHAR(1024) NOT NULL,
    source_domain VARCHAR(255) NOT NULL,
    trust_tier ENUM('government','association','filing','research','other') NOT NULL DEFAULT 'other',
    summary TEXT NOT NULL,
    suggested_industries_json JSON NOT NULL,
    suggested_regions_json JSON NOT NULL,
    status ENUM('PENDING','APPROVED','REJECTED','INGESTED','FAILED') NOT NULL DEFAULT 'PENDING',
    document_id VARCHAR(64) NULL,
    document_version_id VARCHAR(64) NULL,
    error_message TEXT NULL,
    created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    reviewed_at TIMESTAMP(6) NULL,
    active_url_hash BINARY(32) GENERATED ALWAYS AS
        (IF(status IN ('PENDING','APPROVED','INGESTED'), UNHEX(SHA2(source_url,256)), NULL)) STORED UNIQUE,
    INDEX review_queue (status, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
