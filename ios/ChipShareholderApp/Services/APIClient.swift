import Foundation

enum APIError: LocalizedError {
    case invalidURL
    case httpError(Int)
    case decodingError(Error)

    var errorDescription: String? {
        switch self {
        case .invalidURL: return "無效的 API 網址"
        case .httpError(let code): return "伺服器回應異常 (HTTP \(code))"
        case .decodingError(let err): return "資料解析失敗：\(err.localizedDescription)"
        }
    }
}

/// 非同步 RESTful API Client（支援自動 Fallback 至 MockDataProvider 避免無後端時畫面空白）
final class APIClient {
    static let shared = APIClient()

    private(set) var baseURL: String = "https://chip-shareholder-api.onrender.com/api/v1"
    private(set) var useOfflineMock: Bool = false

    private let session: URLSession
    private let decoder: JSONDecoder
    private let encoder: JSONEncoder

    private init() {
        let cfg = URLSessionConfiguration.default
        // 預留 Render 免費方案休眠喚醒（Cold Start）等待時間
        cfg.timeoutIntervalForRequest = 45.0
        self.session = URLSession(configuration: cfg)
        self.decoder = JSONDecoder()
        self.encoder = JSONEncoder()
    }

    func configure(baseURL: String, useOfflineMock: Bool) {
        self.baseURL = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        self.useOfflineMock = useOfflineMock
    }

    private func request<T: Decodable>(
        path: String,
        method: String = "GET",
        queryItems: [URLQueryItem] = [],
        body: Data? = nil
    ) async throws -> T {
        guard var components = URLComponents(string: "\(baseURL)\(path)") else {
            throw APIError.invalidURL
        }
        if !queryItems.isEmpty {
            components.queryItems = queryItems
        }
        guard let url = components.url else { throw APIError.invalidURL }

        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body

        let (data, response) = try await session.data(for: req)
        if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
            throw APIError.httpError(http.statusCode)
        }
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    // MARK: - Market & Rankings

    func fetchMarketOverview() async -> MarketOverview {
        if useOfflineMock { return MockDataProvider.marketOverview }
        do {
            return try await request(path: "/market/overview")
        } catch {
            return MockDataProvider.marketOverview
        }
    }

    func fetchRankings(
        market: MarketScope,
        dimension: RankingDimension,
        periodDays: Int,
        sortAscending: Bool,
        excludeLowVolume: Bool,
        majorThresholdLots: Int = 1000
    ) async -> RankingResponse {
        if useOfflineMock {
            return MockDataProvider.mockRankings(market: market, dimension: dimension, periodDays: periodDays)
        }
        do {
            return try await request(
                path: "/rankings",
                queryItems: [
                    URLQueryItem(name: "market", value: market.rawValue),
                    URLQueryItem(name: "dimension", value: dimension.rawValue),
                    URLQueryItem(name: "period_days", value: "\(periodDays)"),
                    URLQueryItem(name: "sort_order", value: sortAscending ? "asc" : "desc"),
                    URLQueryItem(name: "exclude_low_volume", value: excludeLowVolume ? "true" : "false"),
                    URLQueryItem(name: "major_threshold_lots", value: "\(majorThresholdLots)"),
                    URLQueryItem(name: "limit", value: "50")
                ]
            )
        } catch {
            return MockDataProvider.mockRankings(market: market, dimension: dimension, periodDays: periodDays)
        }
    }

    // MARK: - Stocks & Charts

    func fetchStocks(ids: [String]? = nil, query: String = "", majorThresholdLots: Int = 1000) async -> [StockSummary] {
        if useOfflineMock {
            if let ids { return MockDataProvider.stocks.filter { ids.contains($0.stockId) } }
            if query.isEmpty { return MockDataProvider.stocks }
            return MockDataProvider.stocks.filter { $0.stockId.contains(query) || $0.name.contains(query) }
        }
        var items = [URLQueryItem(name: "major_threshold_lots", value: "\(majorThresholdLots)")]
        if let ids, !ids.isEmpty {
            items.append(URLQueryItem(name: "ids", value: ids.joined(separator: ",")))
        } else if !query.isEmpty {
            items.append(URLQueryItem(name: "q", value: query))
        }
        do {
            return try await request(path: "/stocks", queryItems: items)
        } catch {
            if let ids { return MockDataProvider.stocks.filter { ids.contains($0.stockId) } }
            return MockDataProvider.stocks
        }
    }

    func fetchStockDetail(stockId: String, majorLots: Int = 1000, minorLots: Int = 10) async -> StockDetailResponse {
        if useOfflineMock { return MockDataProvider.mockDetail(stockId: stockId) }
        do {
            return try await request(
                path: "/stocks/\(stockId)",
                queryItems: [
                    URLQueryItem(name: "major_threshold_lots", value: "\(majorLots)"),
                    URLQueryItem(name: "minor_threshold_lots", value: "\(minorLots)")
                ]
            )
        } catch {
            return MockDataProvider.mockDetail(stockId: stockId)
        }
    }

    func fetchAlignedChart(stockId: String, majorLots: Int = 1000, minorLots: Int = 10, days: Int = 60) async -> AlignedChartResponse {
        if useOfflineMock { return MockDataProvider.mockAlignedChart(stockId: stockId, majorLots: majorLots) }
        do {
            return try await request(
                path: "/stocks/\(stockId)/charts/aligned",
                queryItems: [
                    URLQueryItem(name: "major_threshold_lots", value: "\(majorLots)"),
                    URLQueryItem(name: "minor_threshold_lots", value: "\(minorLots)"),
                    URLQueryItem(name: "days", value: "\(days)")
                ]
            )
        } catch {
            return MockDataProvider.mockAlignedChart(stockId: stockId, majorLots: majorLots)
        }
    }

    func fetchMultiIntervalKLine(stockId: String, interval: String = "1d", adjusted: Bool = false, limit: Int = 100) async -> KLineResponse? {
        if useOfflineMock { return nil }
        return try? await request(
            path: "/stocks/\(stockId)/kline",
            queryItems: [
                URLQueryItem(name: "interval", value: interval),
                URLQueryItem(name: "adjusted", value: adjusted ? "true" : "false"),
                URLQueryItem(name: "limit", value: "\(limit)")
            ]
        )
    }

    func fetchMediaNews(stockId: String, limit: Int = 15) async -> [MediaNewsItem] {
        if useOfflineMock { return [] }
        let res: MediaNewsResponse? = try? await request(
            path: "/stocks/\(stockId)/news",
            queryItems: [URLQueryItem(name: "limit", value: "\(limit)")]
        )
        return res?.items ?? []
    }

    func fetchRevenueSeries(stockId: String, mode: String = "month") async -> RevenueResponse? {
        if useOfflineMock { return nil }
        return try? await request(
            path: "/stocks/\(stockId)/fundamentals/revenue",
            queryItems: [URLQueryItem(name: "mode", value: mode)]
        )
    }

    func fetchDividendSeries(stockId: String) async -> DividendResponse? {
        if useOfflineMock { return nil }
        return try? await request(path: "/stocks/\(stockId)/fundamentals/dividends")
    }

    func fetchStockChips(stockId: String, majorLots: Int = 1000, minorLots: Int = 10) async -> StockChipDetail {
        do {
            return try await request(
                path: "/stocks/\(stockId)/chips",
                queryItems: [
                    URLQueryItem(name: "major_threshold_lots", value: "\(majorLots)"),
                    URLQueryItem(name: "minor_threshold_lots", value: "\(minorLots)")
                ]
            )
        } catch {
            let s = MockDataProvider.stocks.first(where: { $0.stockId == stockId }) ?? MockDataProvider.stocks[0]
            return StockChipDetail(
                stockId: stockId,
                majorThresholdLots: majorLots,
                minorThresholdLots: minorLots,
                summary: s.chipSummary,
                levels: [
                    TDCCLevel(level: 1, label: "1-999股", holders: 320000, shares: 95000000, ratioPct: 0.4, isMajor: false, isMinor: true),
                    TDCCLevel(level: 2, label: "1-5張", holders: 680000, shares: 1120000000, ratioPct: 4.5, isMajor: false, isMinor: true),
                    TDCCLevel(level: 12, label: "400-600張", holders: 320, shares: 158000000, ratioPct: 4.1, isMajor: majorLots <= 400, isMinor: false),
                    TDCCLevel(level: 15, label: "1,000張以上", holders: 1542, shares: 19200000000, ratioPct: 84.1, isMajor: true, isMinor: false)
                ],
                history: []
            )
        }
    }

    // MARK: - Strategies

    func fetchStrategyPresets() async -> [StrategyPreset] {
        if useOfflineMock { return MockDataProvider.presets }
        do {
            return try await request(path: "/strategies/presets")
        } catch {
            return MockDataProvider.presets
        }
    }

    func runStrategyScreen(_ payload: StrategyScreenRequest) async -> StrategyScreenResponse {
        if !useOfflineMock, let body = try? encoder.encode(payload) {
            if let res: StrategyScreenResponse = try? await request(path: "/strategies/screen", method: "POST", body: body) {
                return res
            }
        }
        let items = MockDataProvider.stocks.map { s in
            StrategyMatchedStock(
                stockId: s.stockId, name: s.name, market: s.market, industry: s.industry,
                price: s.price, changePct: s.changePct, volume: s.volume,
                majorRatioPct: s.chipSummary?.majorRatioPct ?? 70,
                majorRatioWow: s.chipSummary?.majorRatioWow ?? 0.35,
                minorRatioWow: s.chipSummary?.minorRatioWow ?? -0.25,
                inst5dNet: 6420, foreignTrustBuyDays: 3,
                insiderHoldingPct: s.fundamental?.insiderHoldingPct ?? 12.0,
                matchedReasons: ["千張大戶週增持", "外資投信連 3 日同買", "董監持股穩定"]
            )
        }
        return StrategyScreenResponse(
            presetId: payload.presetId, tradeDate: "2026-12-18", tdccDate: "2026-12-18",
            totalMatched: items.count, items: items
        )
    }

    // MARK: - Alerts, Brokers & APNs

    func fetchAlerts() async -> [AlertRule] {
        if useOfflineMock { return [] }
        return (try? await request(path: "/alerts")) ?? []
    }

    func createAlert(stockId: String, stockName: String, alertType: String, threshold: Double) async -> AlertRule? {
        struct Payload: Codable {
            let stock_id: String
            let stock_name: String
            let alert_type: String
            let threshold_value: Double
            let is_enabled: Bool
        }
        let body = try? encoder.encode(Payload(stock_id: stockId, stock_name: stockName, alert_type: alertType, threshold_value: threshold, is_enabled: true))
        return try? await request(path: "/alerts", method: "POST", body: body)
    }

    func deleteAlert(id: Int) async {
        struct DelRes: Codable { let deleted: Int }
        let _: DelRes? = try? await request(path: "/alerts/\(id)", method: "DELETE")
    }

    func fetchTrackedBrokers() async -> [TrackedBroker] {
        if useOfflineMock { return [] }
        return (try? await request(path: "/tracked-brokers")) ?? []
    }

    func addTrackedBroker(code: String, name: String, note: String) async -> TrackedBroker? {
        struct Payload: Codable { let broker_code: String; let broker_name: String; let note: String }
        let body = try? encoder.encode(Payload(broker_code: code, broker_name: name, note: note))
        return try? await request(path: "/tracked-brokers", method: "POST", body: body)
    }

    func removeTrackedBroker(id: Int) async {
        struct DelRes: Codable { let deleted: Int }
        let _: DelRes? = try? await request(path: "/tracked-brokers/\(id)", method: "DELETE")
    }

    func registerAPNsToken(deviceToken: String, weeklyTDCC: Bool, dailyInst: Bool, priceAlert: Bool) async throws {
        struct Payload: Codable {
            let device_token: String
            let platform: String
            let weekly_tdcc_push: Bool
            let daily_inst_push: Bool
            let price_alert_push: Bool
        }
        struct Ack: Codable { let status: String }
        let body = try encoder.encode(
            Payload(
                device_token: deviceToken,
                platform: "ios",
                weekly_tdcc_push: weeklyTDCC,
                daily_inst_push: dailyInst,
                price_alert_push: priceAlert
            )
        )
        let _: Ack = try await request(path: "/devices/apns", method: "POST", body: body)
    }
}
