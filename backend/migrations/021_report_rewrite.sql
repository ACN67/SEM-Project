-- Chapter rewrite jobs (R12). Apply once after 020 on the same database.
-- Full report runs and plain retries leave these columns NULL.

ALTER TABLE jobs
    ADD COLUMN base_version_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD COLUMN rewrite_scope ENUM('chapter','dependents') NULL,
    ADD COLUMN target_chapter_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD INDEX jobs_base_version (report_id, base_version_id),
    ADD CONSTRAINT jobs_base_version FOREIGN KEY (report_id, base_version_id)
        REFERENCES report_versions (report_id, version_id);
