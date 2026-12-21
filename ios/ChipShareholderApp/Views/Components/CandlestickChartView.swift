import Charts
import SwiftUI

/// 原生 Swift Charts 互動式 K 線圖（支援手指拖曳逐日十字標線 + MA5/MA20 + 成交量）
struct CandlestickChartView: View {
    let points: [AlignedChartPoint]
    let keyLevels: SupportResistance?

    @State private var selectedIndex: Int?

    private var activePoint: AlignedChartPoint? {
        guard !points.isEmpty else { return nil }
        if let idx = selectedIndex, idx >= 0, idx < points.count {
            return points[idx]
        }
        return points.last
    }

    private var priceDomain: ClosedRange<Double> {
        let lows = points.map(\.low)
        let highs = points.map(\.high)
        let lo = (lows.min() ?? 0) * 0.985
        let hi = (highs.max() ?? 100) * 1.015
        return lo...max(hi, lo + 1)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // 手指滑動十字標線即時讀值列
            if let pt = activePoint {
                HStack(spacing: 8) {
                    Text(pt.tradeDate)
                        .foregroundColor(.secondary)
                    Text("開 \(String(format: "%.1f", pt.open))")
                    Text("高 \(String(format: "%.1f", pt.high))").foregroundColor(StockTheme.upRed)
                    Text("低 \(String(format: "%.1f", pt.low))").foregroundColor(StockTheme.downGreen)
                    Text("收 \(String(format: "%.1f", pt.close))").bold()
                    Spacer()
                }
                .font(.caption2.monospacedDigit())
            }

            HStack(spacing: 12) {
                Label("MA5", systemImage: "minus").foregroundColor(.orange)
                Label("MA20", systemImage: "minus").foregroundColor(.cyan)
                if let levels = keyLevels {
                    Spacer()
                    Text("支撐 \(String(format: "%.1f", levels.supportPrice)) / 壓力 \(String(format: "%.1f", levels.resistancePrice))")
                        .foregroundColor(.secondary)
                }
            }
            .font(.caption2.monospacedDigit())

            // 上半部：K 線 + MA5/MA20 + 垂直/水平十字標線
            Chart {
                ForEach(points) { pt in
                    let isUp = pt.close >= pt.open
                    let candleColor = isUp ? StockTheme.upRed : StockTheme.downGreen

                    RectangleMark(
                        x: .value("日期", pt.parsedDate),
                        yStart: .value("低", pt.low),
                        yEnd: .value("高", pt.high),
                        width: .fixed(1.5)
                    )
                    .foregroundStyle(candleColor)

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

                if let idx = selectedIndex, idx >= 0, idx < points.count {
                    let pt = points[idx]
                    RuleMark(x: .value("選取日", pt.parsedDate))
                        .foregroundStyle(Color.white.opacity(0.65))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                    RuleMark(y: .value("收盤價", pt.close))
                        .foregroundStyle(Color.white.opacity(0.55))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                }
            }
            .chartYScale(domain: priceDomain)
            .chartXAxis(.hidden)
            .chartOverlay { proxy in
                GeometryReader { geo in
                    Rectangle()
                        .fill(.clear)
                        .contentShape(Rectangle())
                        .gesture(
                            DragGesture(minimumDistance: 0)
                                .onChanged { value in
                                    guard !points.isEmpty else { return }
                                    let ratio = max(0, min(1, value.location.x / max(1, geo.size.width)))
                                    selectedIndex = min(points.count - 1, max(0, Int(round(ratio * Double(points.count - 1)))))
                                }
                        )
                }
            }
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
                if let idx = selectedIndex, idx >= 0, idx < points.count {
                    RuleMark(x: .value("選取日", points[idx].parsedDate))
                        .foregroundStyle(Color.white.opacity(0.65))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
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
