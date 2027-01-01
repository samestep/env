#pragma once

#include "esphome.h"
#include <esp_heap_caps.h>
#include <mbedtls/base64.h>
#include <deque>
#include <mutex>

namespace voice_archive {
using namespace esphome;

// The microphone task only writes this PSRAM ring. The main loop queues
// ranges by absolute byte position, so a late upload cannot leak idle audio.
constexpr size_t CLIP = 16000 * 2 * 3 / 2;
constexpr size_t CAPACITY = 4 * CLIP;
constexpr size_t CHUNK = 1536;
inline uint8_t *ring;
inline std::mutex lock;
inline uint64_t produced;

struct Range {
  uint32_t id;
  uint64_t begin, next, end;
  bool microphone;
};
inline std::deque<Range> pending;
inline uint32_t serial, detected_at;
inline bool enabled, saw_running;
inline std::map<std::string, std::string> idle;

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
  pending.clear();
  idle.clear();
  std::lock_guard guard(lock);
  produced = 0;
}

inline void setup(microphone::Microphone *mic) {
  // A stock HA would broadcast these frames as public ESPHome events.
  // Require a positive response from our receiver on each connection.
  api::global_api_server->subscribe_home_assistant_state(
      "sensor.voice_archive_protocol_v2", nullptr, [](StringRef version) {
        enabled = version == "voice-archive-v2";
        reset();
      });
  ring = static_cast<uint8_t *>(heap_caps_malloc(CAPACITY, MALLOC_CAP_SPIRAM));
  if (!ring) {
    ESP_LOGE("archive", "Insufficient PSRAM for wake audio");
    return;
  }
  // Match micro_wake_word's channel and gain. A passive tap cannot start the mic.
  static microphone::MicrophoneSource source(mic, 16, 4, true);
  source.add_channel(1);
  source.add_data_callback([](const microphone::AudioCapture &capture) {
    auto data = capture.data;
    std::lock_guard guard(lock);
    produced += data.size();
    if (data.size() > CAPACITY) data = data.last(CAPACITY);
    const size_t cursor = (produced - data.size()) % CAPACITY;
    const size_t first = std::min(CAPACITY - cursor, data.size());
    memcpy(ring + cursor, data.data(), first);
    memcpy(ring, data.data() + first, data.size() - first);
  });
}

inline uint64_t position() {
  std::lock_guard guard(lock);
  return produced;
}

// Only the last range can be open. Freeze its endpoint immediately even
// if the network is still draining earlier frames.
inline bool active() {
  return !pending.empty() && pending.back().end == UINT64_MAX;
}

inline void finish() {
  if (active()) {
    auto &stream = pending.back();
    stream.end = position();
    idle = {{"kind", "idle"}, {"ms", std::to_string(millis())},
            {"id", std::to_string(stream.id)}, {"mic_bytes", std::to_string(stream.end - stream.begin)}};
  }
  if (!idle.empty() && send(idle)) idle.clear();
}

inline void detect(const micro_wake_word::DetectionEvent &event, const char *action) {
  if (!enabled || !ring) return;
  const bool start = strcmp(action, "start") == 0;
  if (start) finish();
  if (!idle.empty()) return;
  const uint32_t now = millis();
  const uint64_t boundary = position();
  const uint64_t begin = boundary - std::min<uint64_t>(boundary, CLIP);
  ++serial;
  if (!send({{"kind", "detect"}, {"action", action}, {"id", std::to_string(serial)},
             {"ms", std::to_string(now)}, {"bytes", std::to_string(boundary - begin)},
             {"continuous", start ? "1" : "0"},
             {"word", *event.wake_word}, {"model", event.id ? *event.id : ""},
             {"score", std::to_string(event.average_probability)},
             {"cutoff", std::to_string(event.probability_cutoff)}})) return;

  // Keep interruption clips independently accessible without restarting the
  // live track. Dropped or overwritten ranges show up as missing bytes on HA.
  while (pending.size() > 6) pending.pop_front();
  pending.insert(pending.end() - (active() ? 1 : 0), {serial, begin, begin, boundary, false});
  if (start) {
    pending.push_back({serial, boundary, boundary, UINT64_MAX, true});
    detected_at = now;
    saw_running = false;
  }
}

// One packet per loop. Never encode or send while holding the microphone lock.
inline void drain() {
  if (pending.empty()) return;
  if (active()) {
    // A wake chime can delay start by 300 ms. Handle failed starts too.
    if (voice_assistant::global_voice_assistant->is_running_or_continuous())
      saw_running = true;
    else if (saw_running || uint32_t(millis() - detected_at) >= 1000)
      finish();
  } else if (!idle.empty()) {
    finish();
  }
  if (!idle.empty()) return;

  auto &range = pending.front();
  static uint8_t pcm[CHUNK];
  size_t count;
  {
    std::lock_guard guard(lock);
    const uint64_t limit = std::min(range.end, produced);
    if (produced - range.next > CAPACITY) range.next = std::min(limit, produced - CAPACITY);
    count = std::min<uint64_t>(CHUNK, limit - range.next);
    if (range.end == UINT64_MAX && count < CHUNK) return;
    const size_t cursor = range.next % CAPACITY;
    const size_t first = std::min(CAPACITY - cursor, count);
    memcpy(pcm, ring + cursor, first);
    memcpy(pcm + first, ring, count - first);
  }
  if (count) {
    std::string encoded(4 * (CHUNK / 3) + 1, '\0');
    size_t size;
    if (mbedtls_base64_encode(reinterpret_cast<unsigned char *>(encoded.data()),
                              encoded.size(), &size, pcm, count) != 0) return;
    encoded.resize(size);
    if (!send({{"kind", range.microphone ? "mic" : "audio"}, {"id", std::to_string(range.id)},
               {"offset", std::to_string(range.next - range.begin)}, {"pcm", encoded}})) return;
    range.next += count;
  }
  if (range.next == range.end) pending.pop_front();
}
}  // namespace voice_archive
