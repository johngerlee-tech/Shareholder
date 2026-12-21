import Foundation

@MainActor
final class StockDetailViewModel: ObservableObject {
    @Published var detail: StockDetailResponse?
    @Published var alignedChart: AlignedChartResponse?
    @Published var chipDetail: StockChipDetail?
    @Published var searchResults: [StockSummary] = []
    @Published var isLoading: Bool = false

    func loadStock(stockId: String, majorLots: Int, minorLots: Int, historyDays: Int = 60) async {
        isLoading = true
        defer { isLoading = false }
        async let dTask = APIClient.shared.fetchStockDetail(
            stockId: stockId, majorLots: majorLots, minorLots: minorLots
        )
        async let cTask = APIClient.shared.fetchAlignedChart(
            stockId: stockId, majorLots: majorLots, minorLots: minorLots, days: historyDays
        )
        async let chipTask = APIClient.shared.fetchStockChips(
            stockId: stockId, majorLots: majorLots, minorLots: minorLots
        )
        detail = await dTask
        alignedChart = await cTask
        chipDetail = await chipTask
    }

    func search(query: String) async {
        searchResults = await APIClient.shared.fetchStocks(query: query)
    }
}
