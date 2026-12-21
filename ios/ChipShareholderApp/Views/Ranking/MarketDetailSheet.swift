import SwiftUI

struct MarketDetailSheet: View {
    let overview: MarketOverview
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section("指數與成交量（\(overview.tradeDate)）") {
                    detailRow("加權指數", String(format: "%.2f", overview.taiexClose), StockTheme.formatSigned(overview.taiexChangePct, suffix: "%"), overview.taiexChange)
                    detailRow("上市成交量", String(format: "%.1f 億", overview.taiexVolumeBillion), "", 0)
                    detailRow("櫃買指數", String(format: "%.2f", overview.tpexClose), StockTheme.formatSigned(overview.tpexChangePct, suffix: "%"), overview.tpexChange)
                    detailRow("上櫃成交量", String(format: "%.1f 億", overview.tpexVolumeBillion), "", 0)
                }

                Section("三大法人買賣超（億元）") {
                    detailRow("外資", StockTheme.formatSigned(overview.foreignNetBillion, decimals: 1, suffix: " 億"), "", overview.foreignNetBillion)
                    detailRow("投信", StockTheme.formatSigned(overview.trustNetBillion, decimals: 1, suffix: " 億"), "", overview.trustNetBillion)
                    detailRow("自營商", StockTheme.formatSigned(overview.dealerNetBillion, decimals: 1, suffix: " 億"), "", overview.dealerNetBillion)
                    detailRow("合計", StockTheme.formatSigned(overview.totalInstBillion, decimals: 1, suffix: " 億"), "", overview.totalInstBillion)
                }

                Section("融資融券與期貨籌碼") {
                    detailRow("融資餘額", String(format: "%.1f 億", overview.marginBalanceBillion), StockTheme.formatSigned(overview.marginChangeBillion, decimals: 1, suffix: " 億"), overview.marginChangeBillion)
                    detailRow("融券餘額", "\(overview.shortBalanceLots) 張", "\(overview.shortChangeLots >= 0 ? "+" : "")\(overview.shortChangeLots) 張", Double(overview.shortChangeLots))
                    detailRow("台指期外資未平倉淨口數", "\(overview.txForeignOiNet) 口", "\(overview.txForeignOiChange >= 0 ? "+" : "")\(overview.txForeignOiChange)", Double(overview.txForeignOiChange))
                    detailRow("散戶小台多空比", StockTheme.formatSigned(overview.mtxRetailRatioPct, decimals: 2, suffix: "%"), overview.mtxRetailRatioPct < 0 ? "偏空反指標" : "偏多", overview.mtxRetailRatioPct)
                }
            }
            .navigationTitle("大盤籌碼總覽詳情")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }

    private func detailRow(_ title: String, _ main: String, _ sub: String, _ signValue: Double) -> some View {
        HStack {
            Text(title)
            Spacer()
            VStack(alignment: .trailing, spacing: 2) {
                Text(main)
                    .font(.subheadline.bold().monospacedDigit())
                    .foregroundColor(signValue == 0 ? .primary : StockTheme.color(for: signValue))
                if !sub.isEmpty {
                    Text(sub)
                        .font(.caption2.monospacedDigit())
                        .foregroundColor(.secondary)
                }
            }
        }
    }
}
