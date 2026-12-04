package com.example.enterprise.internal;

import com.example.enterprise.config.AgentServiceProperties;
import com.example.enterprise.file.FileException;
import com.example.enterprise.internal.InternalFileService.SharedFile;
import com.example.enterprise.internal.KnowledgeFileTicketStore.FileGrant;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/internal/v1/files")
public class InternalFileController {

    static final String TOKEN_HEADER = "X-Agent-Token";
    static final String TICKET_HEADER = "X-Knowledge-File-Ticket";

    private final InternalFileService files;
    private final KnowledgeFileTicketStore tickets;
    private final AgentServiceProperties properties;

    public InternalFileController(
            InternalFileService files,
            KnowledgeFileTicketStore tickets,
            AgentServiceProperties properties) {
        this.files = files;
        this.tickets = tickets;
        this.properties = properties;
    }

    @GetMapping("/{fileId}/content")
    public ResponseEntity<byte[]> content(
            @RequestHeader(value = TOKEN_HEADER, required = false) String token,
            @RequestHeader(value = TICKET_HEADER, required = false) String ticket,
            @PathVariable UUID fileId) {
        if (!tokenMatches(token)) {
            throw new FileException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        FileGrant grant = tickets.consume(ticket)
                .orElseThrow(() -> new FileException(HttpStatus.UNAUTHORIZED, "未认证"));
        SharedFile file = files.read(grant, fileId);
        String encoded = URLEncoder.encode(file.filename(), StandardCharsets.UTF_8).replace("+", "%20");
        return ResponseEntity.ok()
                .contentType(MediaType.parseMediaType(file.mediaType()))
                .contentLength(file.content().length)
                .header("X-File-Tenant", file.tenantId().toString())
                .header("X-File-Id", file.fileId().toString())
                .header("X-Contract-Id", file.contractId().toString())
                .header("X-File-Checksum", file.checksumSha256())
                .header("X-File-Extension", file.extension())
                .header("X-File-Name", encoded)
                .header(HttpHeaders.CACHE_CONTROL, "no-store")
                .body(file.content());
    }

    private boolean tokenMatches(String provided) {
        String expected = properties.getInternalToken() == null ? "" : properties.getInternalToken();
        byte[] expectedBytes = expected.getBytes(StandardCharsets.UTF_8);
        byte[] providedBytes = (provided == null ? "" : provided).getBytes(StandardCharsets.UTF_8);
        if (expectedBytes.length == 0 || expectedBytes.length != providedBytes.length) {
            return false;
        }
        return MessageDigest.isEqual(expectedBytes, providedBytes);
    }
}
