package com.example.enterprise.policy;

import com.example.enterprise.auth.AuthenticatedUser;
import com.example.enterprise.common.response.ApiResponse;
import com.example.enterprise.file.FileViews.PendingDownload;
import com.example.enterprise.identity.IdentityException;
import com.example.enterprise.policy.PolicyViews.PolicyView;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.util.List;
import java.util.UUID;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/v1/policies")
public class PolicyController {

    private final PolicyService policies;

    public PolicyController(PolicyService policies) {
        this.policies = policies;
    }

    @GetMapping
    public ApiResponse<List<PolicyView>> list() {
        return ApiResponse.success(policies.list(currentUser()));
    }

    @GetMapping("/{policyId}")
    public ApiResponse<PolicyView> get(@PathVariable UUID policyId) {
        return ApiResponse.success(policies.get(currentUser(), policyId));
    }

    @PostMapping(consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public ApiResponse<PolicyView> create(
            @RequestParam("title") String title,
            @RequestParam("file") MultipartFile file) throws IOException {
        return ApiResponse.success(policies.create(
                currentUser(), title, file.getOriginalFilename(), file.getBytes()));
    }

    @PostMapping("/{policyId}/disable")
    public ApiResponse<PolicyView> disable(@PathVariable UUID policyId) {
        return ApiResponse.success(policies.disable(currentUser(), policyId));
    }

    @GetMapping("/{policyId}/download")
    public ResponseEntity<StreamingResponseBody> download(@PathVariable UUID policyId) {
        PendingDownload pending = policies.download(currentUser(), policyId);
        StreamingResponseBody body = output -> {
            try {
                policies.write(pending, output);
            } catch (UncheckedIOException exception) {
                throw exception;
            }
        };
        return ResponseEntity.ok()
                .contentType(MediaType.parseMediaType(pending.file().mediaType()))
                .contentLength(pending.file().byteSize())
                .header(HttpHeaders.CONTENT_DISPOSITION, contentDisposition(pending.file().filename()))
                .body(body);
    }

    private static String contentDisposition(String filename) {
        String ascii = filename.replaceAll("[^A-Za-z0-9._-]", "_");
        if (ascii.isBlank()) {
            ascii = "file";
        }
        String encoded = java.net.URLEncoder.encode(filename, java.nio.charset.StandardCharsets.UTF_8).replace("+", "%20");
        return "attachment; filename=\"" + ascii + "\"; filename*=UTF-8''" + encoded;
    }

    private static AuthenticatedUser currentUser() {
        Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
        if (authentication == null || !(authentication.getPrincipal() instanceof AuthenticatedUser user)) {
            throw new IdentityException(HttpStatus.UNAUTHORIZED, "未认证");
        }
        return user;
    }
}
