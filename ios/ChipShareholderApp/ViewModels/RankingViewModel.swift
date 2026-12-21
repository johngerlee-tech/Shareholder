import Foundation

@MainActor
final class RankingViewModel: ObservableObject {
    @Published var marketOverview: MarketOverview?
    @Published var rankingResponse: RankingResponse?
    @Published var isLoading: Bool = false

    @Published var selectedMarket: MarketScope = .all
    @Published var selectedDimension: RankingDimension = .tdccMajor
    @Published var periodDays: Int = 5 // 法人日更 1 / 5 / 20 日
    @Published var sortAscending: Bool = false
    @Published var excludeLowVolume: Bool = true
    @Published var majorThresholdLots: Int = 1000

    func loadAll() async {
        isLoading = true
        defer { isLoading = false }
        async let overviewTask = APIClient.shared.fetchMarketOverview()
        async let rankTask = APIClient.shared.fetchRankings(
            market: selectedMarket,
            dimension: selectedDimension,
            periodDays: periodDays,
            sortAscending: sortAscending,
            excludeLowVolume: excludeLowVolume,
            majorThresholdLots: majorThresholdLots
        )
        marketOverview = await overviewTask
        rankingResponse = await rankTask
    }

    func reloadRankingsOnly() async {
        isLoading = true
        defer { isLoading = false }
        rankingResponse = await APIClient.shared.fetchRankings(
            market: selectedMarket,
            dimension: selectedDimension,
            periodDays: periodDays,
            sortAscending: sortAscending,
            excludeLowVolume: excludeLowVolume,
            majorThresholdLots: majorThresholdLots
        )
    }
}
