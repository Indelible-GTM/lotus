// Lotus transport: one WebSocket to PIPECAT_SMALLWEBRTC_URL (wss://..., Lotus's board.py behind Tailscale Funnel)
// instead of WebRTC, so the board reaches Lotus from any network (WebRTC here was same-LAN only: no STUN/TURN).
// Each binary message is one 20 ms Opus frame, mic up and voice down. The client reconnects by itself.
#include <esp_crt_bundle.h>
#include <esp_log.h>
#include <esp_heap_caps.h>
#include <esp_websocket_client.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include <string.h>

#include "main.h"

static esp_websocket_client_handle_t ws = NULL;

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *event_data) {
  auto *d = (esp_websocket_event_data_t *)event_data;
  if (id == WEBSOCKET_EVENT_CONNECTED) {
    pipecat_webrtc_connected = true;
    ESP_LOGI(LOG_TAG, "Lotus connected");
  } else if (id == WEBSOCKET_EVENT_DISCONNECTED || id == WEBSOCKET_EVENT_CLOSED) {
    pipecat_webrtc_connected = false;
    ESP_LOGW(LOG_TAG, "Lotus disconnected; reconnecting");
  } else if (id == WEBSOCKET_EVENT_DATA && d->op_code == 0x2 && d->payload_offset == 0 && d->data_len == d->payload_len) {
    pipecat_audio_decode((uint8_t *)d->data_ptr, d->data_len);
  } else if (id == WEBSOCKET_EVENT_DATA && d->op_code == 0x1 && d->data_len == 5 && !memcmp(d->data_ptr, "flush", 5)) {
    pipecat_flush_playback();
  } else if (id == WEBSOCKET_EVENT_DATA && d->op_code == 0x1 && d->data_len > 4 && !memcmp(d->data_ptr, "led:", 4)) {
    // What Lotus is doing, for the LED ring (docs/led-ring-ideas.md): "led:idle", "led:work", "led:addressed", ...
    if (!pipecat_led_set_named(d->data_ptr + 4, d->data_len - 4))
      ESP_LOGW(LOG_TAG, "unknown LED state: %.*s", d->data_len - 4, d->data_ptr + 4);
  }
}

// Mic frames go through a queue (10 s, in PSRAM) to their own sender, so a slow moment on the network waits instead of
// hanging up. Internal RAM is the scarce thing here: the Wi-Fi driver and lwIP need it for every packet. With the mic
// task's 30 KB stack and a 16 KB TCP send buffer in it, only ~2 KB was left under load; packets couldn't be built, TCP
// sat retrying, and the socket stalled ~10 s and hung up every 20-80 s. So big things go to PSRAM and the TCP send
// buffer stays at lwIP's default (5760): ~25-30 KB stays free and nothing stalls.
struct Frame { uint16_t len; uint8_t data[254]; };
static QueueHandle_t frames = NULL;

void pipecat_ws_send(const uint8_t *data, size_t len) {
  if (!frames || !pipecat_webrtc_connected || len > sizeof(Frame::data)) return;
  Frame f; f.len = len; memcpy(f.data, data, len);
  if (xQueueSend(frames, &f, 0) != pdTRUE) { Frame old; xQueueReceive(frames, &old, 0); xQueueSend(frames, &f, 0); }  // full: drop the oldest
}

static void send_task(void *arg) {
  Frame f;
  while (1) {
    if (xQueueReceive(frames, &f, portMAX_DELAY) == pdTRUE && pipecat_webrtc_connected)
      esp_websocket_client_send_bin(ws, (const char *)f.data, f.len, pdMS_TO_TICKS(8000));
  }
}

static void mic_task(void *arg) {   // captures all the time (keeps I2S drained); frames go out only while connected
  pipecat_init_audio_encoder();
  while (1) pipecat_send_audio(NULL);
}

void pipecat_init_ws() {
  esp_websocket_client_config_t cfg = {};
  cfg.uri = PIPECAT_SMALLWEBRTC_URL;
  cfg.crt_bundle_attach = esp_crt_bundle_attach;
  cfg.reconnect_timeout_ms = 2000;
  cfg.network_timeout_ms = 10000;
  cfg.ping_interval_sec = 10;
  cfg.buffer_size = 2048;
  cfg.task_stack = 8192;
  frames = xQueueCreateWithCaps(500, sizeof(Frame), MALLOC_CAP_SPIRAM);   // 10 s of 20 ms frames
  ws = esp_websocket_client_init(&cfg);
  esp_websocket_register_events(ws, WEBSOCKET_EVENT_ANY, on_event, NULL);
  esp_websocket_client_start(ws);
  if (xTaskCreatePinnedToCoreWithCaps(mic_task, "audio_publisher", 30000, NULL, 7, NULL, 0, MALLOC_CAP_SPIRAM) != pdPASS ||
      xTaskCreatePinnedToCore(send_task, "ws_send", 8192, NULL, 6, NULL, 0) != pdPASS || !frames)
    ESP_LOGE(LOG_TAG, "out of memory starting the mic or sender (queue %p)", frames);
  xTaskCreatePinnedToCore(pipecat_led_task, "led_ring", 4096, NULL, 2, NULL, 1);
}
