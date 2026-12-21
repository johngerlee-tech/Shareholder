import SwiftUI

/// 大盤資訊總覽用的漲跌家數比橫向比例條
struct RatioBarView: View {
    let advancing: Int
    let unchanged: Int
    let declining: Int

    private var total: Double {
        max(1, Double(advancing + unchanged + declining))
    }

    var body: some View {
        VStack(spacing: 6) {
            GeometryReader { geo in
                HStack(spacing: 2) {
                    RoundedRectangle(cornerRadius: 3)
                        .fill(StockTheme.upRed)
                        .frame(width: max(4, geo.size.width * (Double(advancing) / total)))
                    RoundedRectangle(cornerRadius: 3)
                        .fill(Color.gray.opacity(0.5))
                        .frame(width: max(4, geo.size.width * (Double(unchanged) / total)))
                    RoundedRectangle(cornerRadius: 3)
                        .fill(StockTheme.downGreen)
                        .frame(maxWidth: .infinity)
                }
            }
            .frame(height: 8)

            HStack {
                Text("漲 \(advancing)")
                    .foregroundColor(StockTheme.upRed)
                Spacer()
                Text("平 \(unchanged)")
                    .foregroundColor(.secondary)
                Spacer()
                Text("跌 \(declining)")
                    .foregroundColor(StockTheme.downGreen)
            }
            .font(.caption2.monospacedDigit())
        }
    }
}
