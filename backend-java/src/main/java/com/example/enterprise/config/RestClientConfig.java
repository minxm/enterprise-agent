package com.example.enterprise.config;

import com.example.enterprise.internal.InternalTokenAuthenticator;
import com.fasterxml.jackson.databind.DeserializationFeature;
import java.time.Clock;
import java.time.Duration;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.web.client.RestClient;

@Configuration
@EnableConfigurationProperties(AgentServiceProperties.class)
public class RestClientConfig {

    @Bean
    InternalTokenAuthenticator internalTokenAuthenticator(AgentServiceProperties properties, Environment environment) {
        return InternalTokenAuthenticator.load(properties, Clock.systemUTC(), environment.matchesProfiles("prod"));
    }

    @Bean
    RestClient agentRestClient(AgentServiceProperties properties) {
        return create(properties.getBaseUrl(), properties.getConnectTimeout(), properties.getReadTimeout());
    }

    @Bean
    RestClient agentStreamRestClient(AgentServiceProperties properties) {
        return create(properties.getBaseUrl(), properties.getConnectTimeout(), properties.getStreamReadTimeout());
    }

    @Bean
    RestClient agentMultiReviewRestClient(AgentServiceProperties properties) {
        Duration wait = properties.getMultiAgentReadTimeout();
        if (wait.compareTo(properties.getStreamReadTimeout()) < 0) {
            wait = properties.getStreamReadTimeout();
        }
        return create(properties.getBaseUrl(), properties.getConnectTimeout(), wait);
    }

    /**
     * HttpURLConnection 的读超时作用在套接字读取上，响应头或响应体停住都会按时失败。
     */
    public static RestClient create(String baseUrl, Duration connectTimeout, Duration readTimeout) {
        SimpleClientHttpRequestFactory requestFactory = new SimpleClientHttpRequestFactory();
        requestFactory.setConnectTimeout(connectTimeout);
        requestFactory.setReadTimeout(readTimeout);
        return RestClient.builder()
                .baseUrl(trimTrailingSlash(baseUrl))
                .requestFactory(requestFactory)
                .messageConverters(converters -> {
                    for (var converter : converters) {
                        if (converter instanceof MappingJackson2HttpMessageConverter jackson) {
                            jackson.getObjectMapper()
                                    .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false);
                        }
                    }
                })
                .build();
    }

    private static String trimTrailingSlash(String baseUrl) {
        if (baseUrl.endsWith("/")) {
            return baseUrl.substring(0, baseUrl.length() - 1);
        }
        return baseUrl;
    }
}
