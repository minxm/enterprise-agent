package com.example.enterprise.registration;

import com.example.enterprise.common.response.ApiResponse;
import jakarta.validation.Valid;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@Profile({"dev", "prod"})
@RequestMapping("/api/auth")
public class RegistrationController {

    private final RegistrationService registration;

    public RegistrationController(RegistrationService registration) {
        this.registration = registration;
    }

    @PostMapping("/register")
    public ApiResponse<RegistrationView> register(@Valid @RequestBody RegistrationRequest request) {
        return ApiResponse.success(registration.register(request));
    }
}
