import Charts
import SwiftUI

/// 股價與集保大戶持股比例「雙軸時間軸對齊」趨勢圖（原生 Swift Charts）
/// 透過標準化映射（Normalized Scale）在單一高速繪圖層精準疊加股價與大戶比例，並標註左右雙軸參考刻度。
struct DualAxisChipChartView: View {
    let points: [AlignedChartPoint]
    let majorThresholdLots: Int

    private var priceBounds: (min: Double, max: Double) {
        let vals = points.map(\.close)
        let lo = (vals.min() ?? 0) * 0.985
        let hi = (vals.max() ?? 100) * 1.015
        return (lo, max(hi, lo + 1))
    }

    private var ratioBounds: (min: Double, max: Double) {
        let vals = points.compactMap(\.majorRatioPct)
        let lo = max(0, (vals.min() ?? 50) - 1.5)
        let hi = min(100, (vals.max() ?? 80) + 1.5)
        return (lo, max(hi, lo + 1))
    }

    private func normalize(_ value: Double, min: Double, max: Double) -> Double {
        guard max > min else { return 0.5 }
        return (value - min) / (max - min)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label("收盤價（左軸）", systemImage: "circle.fill")
                    .font(.caption2)
                    .foregroundColor(StockTheme.upRed)
                Label("\(majorThresholdLots)張大戶%（右軸）", systemImage: "square.fill")
                    .font(.caption2)
                    .foregroundColor(StockTheme.accentGold)
                Spacer()
            }

            if points.isEmpty {
                Text("暫無對齊資料")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .frame(height: 190)
                    .frame(maxWidth: .infinity)
            } else {
                let pB = priceBounds
                let rB = ratioBounds

                Chart {
                    ForEach(points) { pt in
                        // 大戶持股比例（背景柱狀／階梯面積）
                        if let major = pt.majorRatioPct {
                            let normMajor = normalize(major, min: rB.min, max: rB.max)
                            AreaMark(
                                x: .value("日期", pt.parsedDate),
                                yStart: .value("底", 0.0),
                                yEnd: .value("大戶比例", normMajor)
                            )
                            .foregroundStyle(StockTheme.accentGold.opacity(0.18))
                            .interpolationMethod(.stepEnd)

                            LineMark(
                                x: .value("日期", pt.parsedDate),
                                y: .value("大戶比例線", normMajor),
                                series: .value("Series", "大戶比例")
                            )
                            .foregroundStyle(StockTheme.accentGold)
                            .lineStyle(StrokeStyle(lineWidth: 2.0, dash: [4, 2]))
                            .interpolationMethod(.stepEnd)
                        }

                        // 日收盤價（前景折線）
                        let normPrice = normalize(pt.close, min: pB.min, max: pB.max)
                        LineMark(
                            x: .value("日期", pt.parsedDate),
                            y: .value("收盤價", normPrice),
                            series: .value("Series", "股價")
                        )
                        .foregroundStyle(StockTheme.upRed)
                        .lineStyle(StrokeStyle(lineWidth: 2.2))
                    }
                }
                .chartYScale(domain: 0.0...1.0)
                .chartYAxis {
                    // 左軸：股價
                    AxisMarks(position: .leading, values: [0.0, 0.5, 1.0]) { value in
                        AxisGridLine().foregroundStyle(Color.secondary.opacity(0.2))
                        if let norm = value.as(Double.self) {
                            let price = pB.min + norm * (pB.max - pB.min)
                            AxisValueLabel {
                                Text(String(format: "%.0f", price))
                                    .font(.caption2.monospacedDigit())
                                    .foregroundColor(StockTheme.upRed)
                            }
                        }
                    }
                    // 右軸：大戶持股 %
                    AxisMarks(position: .trailing, values: [0.0, 0.5, 1.0]) { value in
                        if let norm = value.as(Double.self) {
                            let ratio = rB.min + norm * (rB.max - rB.min)
                            AxisValueLabel {
                                Text(String(format: "%.1f%%", ratio))
                                    .font(.caption2.monospacedDigit())
                                    .foregroundColor(StockTheme.accentGold)
                            }
                        }
                    }
                }
                .chartXAxis {
                    AxisMarks(values: .automatic(desiredCount: 4)) { _ in
                        AxisValueLabel(format: .dateTime.month().day())
                            .font(.caption2)
                    }
                }
                .frame(height: 210)
            }
        }
    }
}
