<?php

declare(strict_types=1);

/**
 * Laravel HTTP Client integration example for LLM Sentinel Gateway.
 *
 * Add to config/services.php (never hardcode secrets — read from .env):
 *   'sentinel' => [
 *       'base_url' => env('SENTINEL_BASE_URL', 'http://127.0.0.1:8000/v1'),
 *       'api_key'  => env('SENTINEL_API_KEY'),
 *       'model'    => env('SENTINEL_MODEL', 'openai:gpt-4.1-mini'),
 *   ],
 *
 * Place this class at app/Services/SentinelGatewayClient.php in your Laravel project.
 */

namespace App\Services;

use Illuminate\Support\Facades\Http;
use RuntimeException;

class SentinelGatewayClient
{
    private string $baseUrl;
    private string $apiKey;
    private string $defaultModel;

    public function __construct(?string $baseUrl = null, ?string $apiKey = null, ?string $defaultModel = null)
    {
        $resolvedBase = $baseUrl ?? (string) (function_exists('config')
            ? config('services.sentinel.base_url', 'http://127.0.0.1:8000/v1')
            : (getenv('SENTINEL_BASE_URL') ?: 'http://127.0.0.1:8000/v1'));

        $resolvedKey = $apiKey ?? (string) (function_exists('config')
            ? config('services.sentinel.api_key', '')
            : (getenv('SENTINEL_API_KEY') ?: ''));

        $resolvedModel = $defaultModel ?? (string) (function_exists('config')
            ? config('services.sentinel.model', 'openai:gpt-4.1-mini')
            : (getenv('SENTINEL_MODEL') ?: 'openai:gpt-4.1-mini'));

        if (trim($resolvedKey) === '') {
            throw new RuntimeException('SENTINEL_API_KEY is required.');
        }

        $this->baseUrl = rtrim($resolvedBase, '/');
        $this->apiKey = trim($resolvedKey);
        $this->defaultModel = $resolvedModel;
    }

    /**
     * Send a standard (non-streaming) chat completion request through Sentinel.
     *
     * @param array<int, array{role: string, content: string}> $messages
     * @return array<string, mixed>
     */
    public function chat(array $messages, ?string $model = null, int $maxTokens = 256): array
    {
        $response = Http::baseUrl($this->baseUrl)
            ->withToken($this->apiKey)
            ->acceptJson()
            ->timeout(30)
            ->post('/chat/completions', [
                'model'      => $model ?? $this->defaultModel,
                'messages'   => $messages,
                'max_tokens' => $maxTokens,
                'stream'     => false,
            ]);

        if ($response->status() === 402) {
            throw new RuntimeException('Gateway budget exceeded: ' . (string) $response->json('error.message'));
        }
        if ($response->status() === 422) {
            throw new RuntimeException('Gateway pricing unavailable: ' . (string) $response->json('error.message'));
        }
        if ($response->status() === 429) {
            $retryAfter = (string) ($response->header('Retry-After') ?: '60');
            throw new RuntimeException("Gateway rate limit exceeded; retry after {$retryAfter}s.");
        }
        if ($response->failed()) {
            $code = (string) ($response->json('error.code') ?? 'unknown_error');
            $msg = (string) ($response->json('error.message') ?? $response->body());
            throw new RuntimeException("Gateway HTTP {$response->status()} ({$code}): {$msg}");
        }

        return [
            'content'        => $response->json('choices.0.message.content'),
            'usage'          => $response->json('usage'),
            'sentinel'       => $response->json('sentinel'),
            'provider'       => $response->header('X-Sentinel-Provider'),
            'reservation_id' => $response->header('X-Sentinel-Reservation-ID'),
        ];
    }

    /**
     * Stream SSE content deltas from Sentinel using Laravel's PSR-7 stream body.
     *
     * @param array<int, array{role: string, content: string}> $messages
     * @param callable(string): void $onDelta
     */
    public function streamChat(
        array $messages,
        callable $onDelta,
        ?string $model = null,
        int $maxTokens = 256
    ): void {
        $response = Http::baseUrl($this->baseUrl)
            ->withToken($this->apiKey)
            ->withOptions(['stream' => true])
            ->timeout(60)
            ->post('/chat/completions', [
                'model'      => $model ?? $this->defaultModel,
                'messages'   => $messages,
                'max_tokens' => $maxTokens,
                'stream'     => true,
            ]);

        if ($response->failed()) {
            $code = (string) ($response->json('error.code') ?? 'unknown_error');
            $msg = (string) ($response->json('error.message') ?? $response->body());
            throw new RuntimeException("Gateway stream HTTP {$response->status()} ({$code}): {$msg}");
        }

        $body = $response->toPsrResponse()->getBody();
        $buffer = '';

        while (! $body->eof()) {
            $buffer .= $body->read(1024);
            while (($newlinePos = strpos($buffer, "\n")) !== false) {
                $line = trim(substr($buffer, 0, $newlinePos));
                $buffer = substr($buffer, $newlinePos + 1);

                if (! str_starts_with($line, 'data: ')) {
                    continue;
                }
                $payload = substr($line, 6);
                if ($payload === '[DONE]') {
                    return;
                }
                $decoded = json_decode($payload, true);
                if (! is_array($decoded)) {
                    continue;
                }
                $delta = $decoded['choices'][0]['delta']['content'] ?? null;
                if (is_string($delta) && $delta !== '') {
                    $onDelta($delta);
                }
            }
        }
    }
}
