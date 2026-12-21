import SwiftUI

/// 台股視覺主題（慣例：紅漲綠跌）
enum StockTheme {
    static let upRed = Color(red: 0.92, green: 0.23, blue: 0.26)
    static let downGreen = Color(red: 0.13, green: 0.72, blue: 0.42)
    static let flatGray = Color.secondary
    static let accentGold = Color(red: 0.96, green: 0.71, blue: 0.18)
    static let cardBackground = Color(UIColor.secondarySystemGroupedBackground)

    static func color(for value: Double) -> Color {
        if value > 0.0001 { return upRed }
        if value < -0.0001 { return downGreen }
        return flatGray
    }

    static func color(for value: Int) -> Color {
        if value > 0 { return upRed }
        if value < 0 { return downGreen }
        return flatGray
    }

    static func formatSigned(_ value: Double, decimals: Int = 2, suffix: String = "") -> String {
        let sign = value > 0 ? "+" : ""
        return "\(sign)\(String(format: "%.\(decimals)f", value))\(suffix)"
    }
}

struct MarketBadge: View {
    let market: String

    private var label: String {
        switch market {
        case "TWSE": return "市"
        case "TPEx": return "櫃"
        case "EMERGING": return "興"
        default: return market
        }
    }

    private var tint: Color {
        switch market {
        case "TWSE": return .blue
        case "TPEx": return .purple
        default: return .orange
        }
    }

    var body: some View {
        Text(label)
            .font(.system(size: 10, weight: .bold))
            .foregroundColor(tint)
            .padding(.horizontal, 5)
            .padding(.vertical, 2)
            .background(tint.opacity(0.16))
            .clipShape(RoundedRectangle(cornerRadius: 4))
    }
}
