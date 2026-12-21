import Charts
import SwiftUI

/// 自選股清單用的輕量 Sparkline 迷你趨勢圖（Swift Charts）
struct SparklineView: View {
    let values: [Double]
    let isUp: Bool

    var body: some View {
        if values.count >= 2 {
            let minVal = (values.min() ?? 0) * 0.995
            let maxVal = (values.max() ?? 1) * 1.005
            Chart {
                ForEach(Array(values.enumerated()), id: \.offset) { idx, val in
                    LineMark(
                        x: .value("Day", idx),
                        y: .value("Price", val)
                    )
                    .interpolationMethod(.catmullRom)
                    .foregroundStyle(isUp ? StockTheme.upRed : StockTheme.downGreen)
                    .lineStyle(StrokeStyle(lineWidth: 1.8))

                    AreaMark(
                        x: .value("Day", idx),
                        yStart: .value("Min", minVal),
                        yEnd: .value("Price", val)
                    )
                    .interpolationMethod(.catmullRom)
                    .foregroundStyle(
                        LinearGradient(
                            colors: [(isUp ? StockTheme.upRed : StockTheme.downGreen).opacity(0.25), .clear],
                            startPoint: .top,
                            endPoint: .bottom
                        )
                    )
                }
            }
            .chartXAxis(.hidden)
            .chartYAxis(.hidden)
            .chartYScale(domain: minVal...maxVal)
            .frame(width: 64, height: 28)
        } else {
            Color.clear.frame(width: 64, height: 28)
        }
    }
}
