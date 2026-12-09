#include <assert.h>
#include <esp_event.h>
#include <esp_log.h>
#include <esp_netif.h>
#include <esp_wifi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "main.h"

static bool g_wifi_connected = false;

// Up to five networks (WIFI_SSID, _2 ... _5 in .env); each failed attempt moves on to the next one configured.
static const char *ssids[] = {WIFI_SSID, WIFI_SSID_2, WIFI_SSID_3, WIFI_SSID_4, WIFI_SSID_5},
                  *passwords[] = {WIFI_PASSWORD, WIFI_PASSWORD_2, WIFI_PASSWORD_3, WIFI_PASSWORD_4, WIFI_PASSWORD_5};
static const int NETS = sizeof(ssids) / sizeof(ssids[0]);
static int net = 0;

static void use_network(int i) {
  wifi_config_t c = {};
  strlcpy((char *)c.sta.ssid, ssids[i], sizeof(c.sta.ssid));
  strlcpy((char *)c.sta.password, passwords[i], sizeof(c.sta.password));
  // Join the strongest access point with this name, not the first one heard (the default fast scan). In a mesh home
  // the first can be a far node: on Dec 8 that alone caused 113 mic stalls in 5 minutes; the strongest node, 2.
  c.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;  // the fix; by-signal sorting is already the zeroed default
  ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &c));
  ESP_LOGI(LOG_TAG, "Connecting to WiFi SSID: %s as %s", ssids[i], PIPECAT_MDNS_HOSTNAME);
}

static void pipecat_event_handler(void *arg, esp_event_base_t event_base,
                                  int32_t event_id, void *event_data) {
  if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
    // Keep trying forever: in a car the board powers up before the phone's hotspot (it used to give up after 5).
    // The reason says which: 201 not found (out of range, 5 GHz only, hidden), 15/204/2 wrong password or auth refused.
    wifi_event_sta_disconnected_t *d = (wifi_event_sta_disconnected_t *)event_data;
    ESP_LOGI(LOG_TAG, "Wi-Fi %s: not connected (reason %d, signal %d)", ssids[net], d->reason, d->rssi);
    g_wifi_connected = false;
    do net = (net + 1) % NETS; while (!ssids[net][0]);
    use_network(net);
    esp_wifi_connect();
    ESP_LOGI(LOG_TAG, "Wi-Fi lost or not found; retrying");
  } else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
    ip_event_got_ip_t *event = (ip_event_got_ip_t *)event_data;
    ESP_LOGI(LOG_TAG, "got ip:" IPSTR, IP2STR(&event->ip_info.ip));
    g_wifi_connected = true;
  }
}

void pipecat_init_wifi() {
  ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                             &pipecat_event_handler, NULL));
  ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                             &pipecat_event_handler, NULL));

  ESP_ERROR_CHECK(esp_netif_init());
  esp_netif_t *sta_netif = esp_netif_create_default_wifi_sta();
  assert(sta_netif);
  ESP_ERROR_CHECK(esp_netif_set_hostname(sta_netif, PIPECAT_MDNS_HOSTNAME));

  wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
  ESP_ERROR_CHECK(esp_wifi_init(&cfg));
  ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
  ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
  ESP_ERROR_CHECK(esp_wifi_start());

  // Which networks the board can hear (2.4 GHz only), once at boot: when one won't connect, this shows whether it's
  // in range at all and its exact name.
  wifi_scan_config_t scan = {};
  if (esp_wifi_scan_start(&scan, true) == ESP_OK) {
    uint16_t n = 20;
    wifi_ap_record_t aps[20];
    if (esp_wifi_scan_get_ap_records(&n, aps) == ESP_OK)
      for (int i = 0; i < n; i++) ESP_LOGI(LOG_TAG, "Wi-Fi in range: %s (signal %d, channel %d)", aps[i].ssid, aps[i].rssi, aps[i].primary);
  }

  use_network(net);
  ESP_ERROR_CHECK(esp_wifi_connect());

  // block until we get an IP address
  while (!g_wifi_connected) {
    vTaskDelay(pdMS_TO_TICKS(200));
  }
}

bool pipecat_wifi_connected() { return g_wifi_connected; }
