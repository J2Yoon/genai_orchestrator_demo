// doc_id: CODE-FAB-001
// title: 센서 입력 인터페이스와 CSV 구현 (데모용)
// tags: [interface, csv, fdc_summary, common]
// 설명: 생성 코드는 반드시 ISensorSource를 통해서만 센서 값을 읽는다.
//       CsvSensorSource는 fdc_summary 형식 CSV
//       (wafer_id,step_id,eqp_id,chamber,sensor_id,mean_val,max_val,std_val)를 읽는다.
#pragma once

#include <fstream>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace fab {

struct SensorSummary {
    std::string wafer_id;
    std::string step_id;
    std::string eqp_id;
    std::string chamber;
    std::string sensor_id;
    double mean_val = 0.0;
    double max_val = 0.0;
    double std_val = 0.0;
};

class ISensorSource {
public:
    virtual ~ISensorSource() = default;
    // 다음 레코드. 더 없으면 std::nullopt
    virtual std::optional<SensorSummary> next() = 0;
};

class CsvSensorSource final : public ISensorSource {
public:
    explicit CsvSensorSource(const std::string& path) : in_(path) {
        if (!in_) {
            throw std::runtime_error("cannot open csv: " + path);
        }
        std::string header;
        std::getline(in_, header);  // 헤더 skip
    }

    std::optional<SensorSummary> next() override {
        std::string line;
        while (std::getline(in_, line)) {
            if (line.empty() || line == "\r") {
                continue;
            }
            return parse(line);
        }
        return std::nullopt;
    }

private:
    static SensorSummary parse(const std::string& line) {
        std::vector<std::string> cols;
        std::stringstream ss(line);
        std::string cell;
        while (std::getline(ss, cell, ',')) {
            if (!cell.empty() && cell.back() == '\r') {
                cell.pop_back();
            }
            cols.push_back(cell);
        }
        if (cols.size() != 8) {
            throw std::runtime_error("unexpected column count: " + line);
        }
        SensorSummary s;
        s.wafer_id = cols[0];
        s.step_id = cols[1];
        s.eqp_id = cols[2];
        s.chamber = cols[3];
        s.sensor_id = cols[4];
        s.mean_val = std::stod(cols[5]);
        s.max_val = std::stod(cols[6]);
        s.std_val = std::stod(cols[7]);
        return s;
    }

    std::ifstream in_;
};

}  // namespace fab
