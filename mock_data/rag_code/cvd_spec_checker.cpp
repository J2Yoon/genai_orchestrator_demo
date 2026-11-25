// doc_id: CODE-FAB-005
// title: CVD 레시피 스펙(LSL/USL) 검사기와 재생 실행 예시
// tags: [spec_check, cvd, replay, main_example]
// 설명: 레시피 스펙 기반 단순 검사 + CSV 재생(replay) 실행 main 예시.
//       재생 결과를 집계해 표준 출력으로 요약하는 패턴을 참고한다.
#include <iostream>
#include <map>
#include <string>

#include "sensor_source.hpp"

namespace {

struct Spec {
    double lsl;
    double usl;
};

// 데모 값. 실제로는 recipe_spec 테이블 조회 결과로 생성된 헤더를 사용한다.
const std::map<std::string, Spec> kCvdSpec = {
    {"HEATER_TEMP", {395.0, 405.0}},
    {"CHAMBER_PRESS", {2.3, 2.7}},
    {"SIH4_FLOW", {240.0, 260.0}},
};

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        std::cerr << "usage: cvd_spec_checker <fdc_summary.csv>\n";
        return 2;
    }
    fab::CsvSensorSource src(argv[1]);
    long checked = 0;
    long out_of_spec = 0;
    while (auto rec = src.next()) {
        if (rec->step_id != "CVD_ILD") {
            continue;
        }
        const auto it = kCvdSpec.find(rec->sensor_id);
        if (it == kCvdSpec.end()) {
            continue;
        }
        ++checked;
        if (rec->mean_val < it->second.lsl || rec->mean_val > it->second.usl) {
            ++out_of_spec;
            std::cout << "OOS " << rec->wafer_id << " " << rec->eqp_id << "/" << rec->chamber << " "
                      << rec->sensor_id << "=" << rec->mean_val << "\n";
        }
    }
    std::cout << "checked=" << checked << " out_of_spec=" << out_of_spec << "\n";
    return 0;
}
