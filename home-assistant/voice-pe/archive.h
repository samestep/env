#pragma once

#include "esphome.h"
#include <esp_heap_caps.h>
#include <mbedtls/base64.h>
#include <mutex>

namespace voice_archive {
using namespace esphome;

// Keep the detector's last 1.5 seconds in PSRAM. Only the microphone task
// writes the ring. Snapshot on the main loop, before the stop/start action.
constexpr size_t CLIP = 16000 * 2 * 3 / 2;
constexpr size_t CHUNK = 1536;
struct Clip {
  uint8_t pcm[CLIP];
  size_t length, sent;
  uint32_t serial;
};
inline uint8_t *ring;
inline std::mutex lock;
inline size_t cursor, filled;
inline Clip *clips;
inline unsigned head, pending;
inline uint32_t serial;
inline bool enabled;

inline bool send(const std::map<std::string, std::string> &fields) {
  if (!enabled) return false;
  auto *connection = voice_assistant::global_voice_assistant->get_api_connection();
  if (!connection) return false;
  api::HomeassistantActionRequest msg;
  msg.service = ProgmemStringRef(StringRef("esphome.voice_archive"));
  msg.is_event = true;
  msg.data.init(fields.size());
  for (const auto &[key, value] : fields) {
    auto &entry = msg.data.emplace_back();
    entry.key = ProgmemStringRef(StringRef(key));
    entry.value = ProgmemStringRef(StringRef(value));
  }
  return connection->send_homeassistant_action(msg);
}

inline void reset() {
  pending = 0;
  std::lock_guard guard(lock);
  cursor = filled = 0;
}

inline void setup(microphone::Microphone *mic) {
  // A stock HA would broadcast these frames as public ESPHome events.
  // Require a positive response from our receiver on each connection.
  api::global_api_server->subscribe_home_assistant_state(
      "sensor.voice_archive_protocol", nullptr, [](StringRef version) {
        enabled = version == "voice-archive-v1";
        reset();
      });
  ring = static_cast<uint8_t *>(heap_caps_malloc(CLIP, MALLOC_CAP_SPIRAM));
  clips = static_cast<Clip *>(heap_caps_malloc(3 * sizeof(Clip), MALLOC_CAP_SPIRAM));
  if (!ring || !clips) {
    ESP_LOGE("archive", "Insufficient PSRAM for wake audio");
    return;
  }
  // Match micro_wake_word's channel and gain. A passive tap cannot start the mic.
  static microphone::MicrophoneSource source(mic, 16, 4, true);
  source.add_channel(1);
  source.add_data_callback([](const microphone::AudioCapture &capture) {
    auto data = capture.data;
    if (data.size() > CLIP) data = data.last(CLIP);
    std::lock_guard guard(lock);
    const size_t first = std::min(CLIP - cursor, data.size());
    memcpy(ring + cursor, data.data(), first);
    memcpy(ring, data.data() + first, data.size() - first);
    cursor = (cursor + data.size()) % CLIP;
    filled = std::min(CLIP, filled + data.size());
  });
}

inline void detect(const micro_wake_word::DetectionEvent &event, const char *action) {
  if (!enabled || !ring || !clips) return;
  ++serial;
  size_t bytes = 0;
  if (pending < 3) {
    auto &clip = clips[(head + pending) % 3];
    std::lock_guard guard(lock);
    bytes = clip.length = filled;
    clip.sent = 0;
    clip.serial = serial;
    if (filled == CLIP) memcpy(clip.pcm, ring + cursor, CLIP - cursor);
    memcpy(clip.pcm + filled - cursor, ring, cursor);
  }
  if (send({{"kind", "detect"}, {"action", action}, {"id", std::to_string(serial)},
            {"ms", std::to_string(millis())}, {"bytes", std::to_string(bytes)},
            {"word", *event.wake_word}, {"model", event.id ? *event.id : ""},
            {"score", std::to_string(event.average_probability)},
            {"cutoff", std::to_string(event.probability_cutoff)}}) && bytes)
    ++pending;
}

// Limit work per loop. Never wait for a network write on the microphone task.
inline void drain() {
  if (!pending) return;
  auto &clip = clips[head];
  const size_t count = std::min(CHUNK, clip.length - clip.sent);
  std::string encoded(4 * (CHUNK / 3) + 1, '\0');
  size_t size;
  if (mbedtls_base64_encode(reinterpret_cast<unsigned char *>(encoded.data()),
                            encoded.size(), &size, clip.pcm + clip.sent, count) != 0)
    return;
  encoded.resize(size);
  if (!send({{"kind", "audio"}, {"id", std::to_string(clip.serial)},
             {"offset", std::to_string(clip.sent)}, {"pcm", encoded}})) return;
  clip.sent += count;
  if (clip.sent == clip.length) {
    head = (head + 1) % 3;
    --pending;
  }
}
}  // namespace voice_archive
