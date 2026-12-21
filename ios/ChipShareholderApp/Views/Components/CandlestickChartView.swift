import Charts
import SwiftUI

/// 原生 Swift Charts K 線圖（開高低收 + MA5 / MA20 均線 + 成交量柱狀圖）
struct CandlestickChartView: View {
    let points: [AlignedChartPoint]
    let keyLevels: SupportResistance?

    private var priceDomain: ClosedRange<Double> {
        let lows = points.map(\.low)
        let highs = points.map(\.high)
        let lo = (lows.min() ?? 0) * 0.985
        let hi = (highs.max() ?? 100) * 1.015
        return lo...max(hi, lo + 1)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                Label("MA5", systemImage: "minus")
                    .foregroundColor(.orange)
                Label("MA20", systemImage: "minus")
                    .foregroundColor(.cyan)
                if let levels = keyLevels {
                    Spacer()
                    Text("支撐 \(String(format: "%.1f", levels.supportPrice)) / 壓力 \(String(format: "%.1f", levels.resistancePrice))")
                        .foregroundColor(.secondary)
                }
            }
            .font(.caption2.monospacedDigit())

            // 上半部：K 線 + MA5/MA20
            Chart {
                ForEach(points) { pt in
                    let isUp = pt.close >= pt.open
                    let candleColor = isUp ? StockTheme.upRed : StockTheme.downGreen

                    // 上下影線
                    RectangleMark(
                        x: .value("日期", pt.parsedDate),
                        yStart: .value("低", pt.low),
                        yEnd: .value("高", pt.high),
                        width: .fixed(1.5)
                    )
                    .foregroundStyle(candleColor)

                    // K 棒實體
                    RectangleMark(
                        x: .value("日期", pt.parsedDate),
                        yStart: .value("開", min(pt.open, pt.close)),
                        yEnd: .value("收", max(pt.open, pt.close)),
                        width: .fixed(6)
                    )
                    .foregroundStyle(candleColor)

                    if let ma5 = pt.ma5 {
                        LineMark(
                            x: .value("日期", pt.parsedDate),
                            y: .value("MA5", ma5),
                            series: .value("MA", "MA5")
                        )
                        .foregroundStyle(.orange)
                        .lineStyle(StrokeStyle(lineWidth: 1.3))
                    }

                    if let ma20 = pt.ma20 {
                        LineMark(
                            x: .value("日期", pt.parsedDate),
                            y: .value("MA20", ma20),
                            series: .value("MA", "MA20")
                        )
                        .foregroundStyle(.cyan)
                        .lineStyle(StrokeStyle(lineWidth: 1.3))
                    }
                }
            }
            .chartYScale(domain: priceDomain)
            .chartXAxis(.hidden)
            .frame(height: 190)

            // 下半部：成交量（張）
            Chart {
                ForEach(points) { pt in
                    let isUp = pt.close >= pt.open
                    BarMark(
                        x: .value("日期", pt.parsedDate),
                        y: .value("量", pt.volume),
                        width: .fixed(5)
                    )
                    .foregroundStyle((isUp ? StockTheme.upRed : StockTheme.downGreen).opacity(0.7))
                }
            }
            .chartXAxis {
                AxisMarks(values: .automatic(desiredCount: 4)) { _ in
                    AxisValueLabel(format: .dateTime.month().day())
                        .font(.caption2)
                }
            }
            .chartYAxis {
                AxisMarks(position: .trailing, values: .automatic(desiredCount: 2)) { value in
                    if let v = value.as(Int.self) {
                        AxisValueLabel {
                            Text(v >= 1000 ? "\(v / 1000)K" : "\(v)")
                                .font(.caption2.monospacedDigit())
                        }
                    }
                }
            }
            .frame(height: 70)
        }
    }
}
