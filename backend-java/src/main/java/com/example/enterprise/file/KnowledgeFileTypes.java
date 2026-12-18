package com.example.enterprise.file;

import java.util.Locale;
import java.util.Set;

public final class KnowledgeFileTypes {

    private static final Set<String> TYPES = Set.of("pdf", "docx", "txt");

    private KnowledgeFileTypes() {
    }

    public static boolean accepts(String extension) {
        if (extension == null || extension.isBlank()) {
            return false;
        }
        return TYPES.contains(extension.toLowerCase(Locale.ROOT));
    }
}
