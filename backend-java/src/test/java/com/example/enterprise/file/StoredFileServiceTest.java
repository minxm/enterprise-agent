package com.example.enterprise.file;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.file.StoredFileRepository.StoredFileRow;
import com.example.enterprise.identity.IdentityService;
import com.example.enterprise.identity.TenantContext;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.argThat;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class StoredFileServiceTest {

    private final StoredFileRepository repository = mock(StoredFileRepository.class);
    private final ObjectStorage storage = mock(ObjectStorage.class);
    private final IdentityService identity = mock(IdentityService.class);

    @AfterEach
    void cleanup() {
        SecurityContextHolder.clearContext();
        TenantContext.clear();
    }

    @Test
    void emptyAndOversizedAndUnknownFilesAreRejectedBeforeStorage() {
        StoredFileService service = service(8);
        authenticate();

        FileException empty = assertThrows(FileException.class, () -> service.upload(user(), "a.pdf", new byte[0]));
        FileException oversized = assertThrows(FileException.class, () -> service.upload(user(), "a.pdf", new byte[9]));
        FileException unknown = assertThrows(FileException.class,
                () -> service.upload(user(), "a.exe", "hello".getBytes(StandardCharsets.UTF_8)));

        assertEquals("文件不能为空", empty.getMessage());
        assertEquals("文件大小超出限制", oversized.getMessage());
        assertEquals("不支持的文件类型", unknown.getMessage());
        verify(storage, never()).upload(any(), any(), any(), any());
    }

    @Test
    void databaseFailureDeletesTheUploadedObject() {
        StoredFileService service = service(1024);
        authenticate();
        doThrow(new IllegalStateException("constraint")).when(repository).insert(any());

        FileException exception = assertThrows(FileException.class,
                () -> service.upload(user(), "..\\..\\evil.pdf", "%PDF-1.4\n".getBytes(StandardCharsets.US_ASCII)));

        assertEquals("文件保存失败", exception.getMessage());
        verify(storage).upload(org.mockito.ArgumentMatchers.eq("enterprise-agent"), argThat(key ->
                key.endsWith(".pdf") && !key.contains("evil") && !key.contains("..")), any(), org.mockito.ArgumentMatchers.eq(FileTypes.PDF));
        verify(storage).delete(org.mockito.ArgumentMatchers.eq("enterprise-agent"), argThat(key -> key.endsWith(".pdf")));
    }

    @Test
    void visibleFileRequiresContractReadBeforeMetadataOrBytes() {
        StoredFileService service = service(1024);
        authenticate();
        UUID fileId = UUID.randomUUID();
        when(repository.find(any(), any())).thenReturn(Optional.of(ready(fileId)));
        when(identity.hasPermission(any(), org.mockito.ArgumentMatchers.eq("contract:read"))).thenReturn(false);

        FileException denied = assertThrows(FileException.class, () -> service.get(fileId));
        FileException download = assertThrows(FileException.class, () -> service.open(fileId));
        FileException removed = assertThrows(FileException.class, () -> service.delete(fileId));
        assertEquals(HttpStatus.FORBIDDEN, denied.status());
        assertEquals(HttpStatus.FORBIDDEN, download.status());
        assertEquals(HttpStatus.FORBIDDEN, removed.status());
        verify(storage, never()).download(any(), any());
        verify(storage, never()).delete(any(), any());

        when(repository.find(any(), any())).thenReturn(Optional.empty());
        FileException missing = assertThrows(FileException.class, () -> service.get(UUID.randomUUID()));
        assertEquals(HttpStatus.NOT_FOUND, missing.status());
    }

    @Test
    void listWithoutContractReadDoesNotReturnNames() {
        StoredFileService service = service(1024);
        authenticate();
        when(identity.hasPermission(any(), org.mockito.ArgumentMatchers.eq("contract:read"))).thenReturn(false);

        FileException denied = assertThrows(FileException.class, () -> service.list(0, 20));

        assertEquals(HttpStatus.FORBIDDEN, denied.status());
        verify(repository, never()).listReady(any(), org.mockito.ArgumentMatchers.anyInt(), org.mockito.ArgumentMatchers.anyInt());
    }

    @Test
    void policyFilesStayOffTheGenericContractFileApi() {
        StoredFileService service = service(1024);
        authenticate();
        UUID fileId = UUID.randomUUID();
        when(identity.hasPermission(any(), org.mockito.ArgumentMatchers.eq("contract:read"))).thenReturn(true);
        when(repository.find(any(), any())).thenReturn(Optional.of(ready(fileId)));
        when(repository.referencedByPolicy(any(), any())).thenReturn(true);

        FileException hidden = assertThrows(FileException.class, () -> service.get(fileId));
        FileException download = assertThrows(FileException.class, () -> service.open(fileId));
        FileException removed = assertThrows(FileException.class, () -> service.delete(fileId));
        assertEquals(HttpStatus.NOT_FOUND, hidden.status());
        assertEquals(HttpStatus.NOT_FOUND, download.status());
        assertEquals(HttpStatus.NOT_FOUND, removed.status());
        verify(storage, never()).download(any(), any());
        verify(storage, never()).delete(any(), any());

        var pending = service.openPolicyFile(fileId);
        assertEquals(fileId, pending.file().id());
    }

    private StoredFileService service(long maxBytes) {
        StorageProperties properties = new StorageProperties();
        properties.setBucket("enterprise-agent");
        properties.setMaxBytes(maxBytes);
        return new StoredFileService(repository, storage, properties, identity);
    }

    private static StoredFileRow ready(UUID fileId) {
        return new StoredFileRow(
                fileId,
                UUID.fromString("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
                "owned.pdf",
                "tenant/files/owned.pdf",
                "enterprise-agent",
                "application/pdf",
                12,
                "pdf",
                "abc",
                UUID.fromString("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
                "ready",
                Instant.parse("2026-12-04T00:00:00Z"));
    }

    private void authenticate() {
        SecurityContextHolder.getContext().setAuthentication(UsernamePasswordAuthenticationToken.authenticated(
                user(), null, List.of()));
    }

    private static AuthenticatedUser user() {
        return new AuthenticatedUser(
                UUID.fromString("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
                UUID.fromString("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
                "ada");
    }
}
