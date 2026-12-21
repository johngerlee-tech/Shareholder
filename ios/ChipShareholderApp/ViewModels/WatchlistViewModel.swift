import Foundation

@MainActor
final class WatchlistViewModel: ObservableObject {
    @Published var stocksById: [String: StockSummary] = [:]
    @Published var isLoading: Bool = false
    @Published var showFundamentals: Bool = false

    func loadStocks(for ids: [String], thresholds: [String: StockThresholdConfig]) async {
        guard !ids.isEmpty else {
            stocksById = [:]
            return
        }
        isLoading = true
        defer { isLoading = false }

        // 先批次拉取預設千張大戶資料，針對個別有自訂門檻的個股並行重算
        let batch = await APIClient.shared.fetchStocks(ids: ids, majorThresholdLots: 1000)
        var map = Dictionary(uniqueKeysWithValues: batch.map { ($0.stockId, $0) })

        await withTaskGroup(of: (String, StockSummary?).self) { group in
            for sid in ids {
                if let cfg = thresholds[sid], cfg.majorLots != 1000 {
                    group.addTask {
                        let detail = await APIClient.shared.fetchStockDetail(
                            stockId: sid,
                            majorLots: cfg.majorLots,
                            minorLots: cfg.minorLots
                        )
                        return (sid, detail.stock)
                    }
                }
            }
            for await (sid, updated) in group {
                if let updated {
                    map[sid] = updated
                }
            }
        }
        stocksById = map
    }
}
