// doc_id: CODE-FAB-004
// title: CMP 패드 온도 FDC 인터록 (참고 구현)
// tags: [interlock, cmp, pad_temp, fdc, reference_implementation]
// 설명: 사내 표준 인터록 구조의 참고 예시. 다른 설비/센서용 인터록을 만들 때 이 구조를 따른다.
//   - 대상 필터(설비/챔버/센서) -> 임계치 비교(WARN/HOLD) -> 연속 판정 -> 결과 enum 반환
//   - 설비 쓰기 API를 직접 호출하지 않는다. Hold 실행은 상위 계층 몫.
//   - 임계치는 생성자로 주입(하드코딩 금지). 출처(analysis_id)를 함께 보관.
#pragma once

#include <string>
#include <utility>

#include "consecutive_judge.hpp"
#include "sensor_source.hpp"

namespace fab {

enum class Verdict { kOk, kWarn, kHold, kSkip };

inline const char* to_string(Verdict v) {
    switch (v) {
        case Verdict::kOk: return "OK";
        case Verdict::kWarn: return "WARN";
        case Verdict::kHold: return "HOLD";
        case Verdict::kSkip: return "SKIP";
    }
    return "UNKNOWN";
}

struct InterlockConfig {
    std::string eqp_id;
    std::string chamber;
    std::string sensor_id;
    double warn = 0.0;
    double hold = 0.0;
    std::size_t window = 3;
    std::size_t min_hits = 2;
    std::string source_analysis_id;  // 임계치 출처
};

class PadTempInterlock {
public:
    explicit PadTempInterlock(InterlockConfig cfg)
        : cfg_(std::move(cfg)), judge_(cfg_.window, cfg_.min_hits) {}

    Verdict evaluate(const SensorSummary& s) {
        if (s.eqp_id != cfg_.eqp_id || s.chamber != cfg_.chamber || s.sensor_id != cfg_.sensor_id) {
            return Verdict::kSkip;
        }
        const bool over_hold = s.mean_val >= cfg_.hold;
        if (judge_.push(over_hold)) {
            return Verdict::kHold;
        }
        if (s.mean_val >= cfg_.warn) {
            return Verdict::kWarn;
        }
        return Verdict::kOk;
    }

    const InterlockConfig& config() const { return cfg_; }

private:
    InterlockConfig cfg_;
    ConsecutiveJudge judge_;
};

}  // namespace fab
