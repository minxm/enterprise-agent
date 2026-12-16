-- TXT is stored as its original source type, and the strict decoder used
-- during ingestion is recorded for later support and diagnosis.
ALTER TABLE agent.knowledge_document
    ADD COLUMN source_encoding text;

ALTER TABLE agent.knowledge_document
    DROP CONSTRAINT knowledge_document_file_type_check;

ALTER TABLE agent.knowledge_document
    ADD CONSTRAINT knowledge_document_file_type_check
        CHECK (file_type IN ('pdf', 'docx', 'txt'));

ALTER TABLE agent.knowledge_document
    ADD CONSTRAINT knowledge_document_source_encoding_check
        CHECK (
            (
                file_type = 'txt'
                AND source_encoding IS NOT NULL
                AND source_encoding IN ('utf-8', 'utf-8-sig', 'gb18030')
            )
            OR (file_type IN ('pdf', 'docx') AND source_encoding IS NULL)
        );
