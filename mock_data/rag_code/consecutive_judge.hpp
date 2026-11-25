// doc_id: CODE-FAB-002
// title: 최근 N장 중 M장 초과 연속 판정기
// tags: [interlock, window, noise_filter, common]
// 설명: FDC 인터록 정책(POL-FDC-001 3장)의 "최근 N장 중 M장" 조건 구현.
//       단발 노이즈로 HOLD가 걸리지 않게 한다.
#pragma once

#include <cstddef>
#include <deque>
#include <stdexcept>

namespace fab {

class ConsecutiveJudge {
public:
    ConsecutiveJudge(std::size_t window, std::size_t min_hits) : window_(window), min_hits_(min_hits) {
        if (window == 0 || min_hits == 0 || min_hits > window) {
            throw std::invalid_argument("invalid window/min_hits");
        }
    }

    // exceeded: 이번 Wafer가 임계치를 넘었는지. 반환: 조건 충족 여부
    bool push(bool exceeded) {
        hist_.push_back(exceeded);
        if (hist_.size() > window_) {
            hist_.pop_front();
        }
        std::size_t hits = 0;
        for (bool h : hist_) {
            hits += h ? 1U : 0U;
        }
        return hits >= min_hits_;
    }

    void reset() { hist_.clear(); }

private:
    std::size_t window_;
    std::size_t min_hits_;
    std::deque<bool> hist_;
};

}  // namespace fab
