// doc_id: CODE-FAB-003
// title: EWMA 기반 센서 드리프트 감지기
// tags: [drift, ewma, fdc, statistics]
// 설명: 스펙 안에서 서서히 움직이는 센서(점진 드리프트)를 감지한다.
//       기준 평균/표준편차(정상 구간)를 받아 EWMA 관리한계(L sigma)를 넘으면 drift=true.
#pragma once

#include <cmath>
#include <stdexcept>

namespace fab {

class EwmaDriftDetector {
public:
    // lambda: 0~1 (작을수록 완만), L: 관리한계 배수(보통 3)
    EwmaDriftDetector(double baseline_mean, double baseline_sigma, double lambda = 0.2, double L = 3.0)
        : mu0_(baseline_mean), sigma_(baseline_sigma), lambda_(lambda), L_(L), z_(baseline_mean) {
        if (baseline_sigma <= 0.0 || lambda <= 0.0 || lambda > 1.0) {
            throw std::invalid_argument("invalid ewma parameters");
        }
    }

    // 값 하나 반영. 반환: 상한 관리한계 초과 여부
    bool update(double x) {
        z_ = lambda_ * x + (1.0 - lambda_) * z_;
        ++n_;
        return z_ > upper_limit();
    }

    double value() const { return z_; }

    double upper_limit() const {
        const double factor = (lambda_ / (2.0 - lambda_)) * (1.0 - std::pow(1.0 - lambda_, 2.0 * static_cast<double>(n_)));
        return mu0_ + L_ * sigma_ * std::sqrt(factor);
    }

private:
    double mu0_;
    double sigma_;
    double lambda_;
    double L_;
    double z_;
    long n_ = 0;
};

}  // namespace fab
