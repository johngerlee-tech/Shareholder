import Charts
import SwiftUI

struct StockDetailView: View {
    @EnvironmentObject private var appState: AppState
    @StateObject private var vm = StockDetailViewModel()

    @State private var showSearchSheet: Bool = false
    @State private var searchText: String = ""

    private let majorThresholds = [100, 200, 400, 600, 800, 1000]
    private let minorThresholds = [10, 20, 30, 40, 50, 100]

    private var activeMajorLots: Int {
        appState.threshold(for: appState.activeStockId).majorLots
    }

    private var activeMinorLots: Int {
        appState.threshold(for: appState.activeStockId).minorLots
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // 頂部固定報價、代號/名稱、漲跌幅與自選星號
                if let stock = vm.detail?.stock {
                    fixedQuoteHeader(stock)
                }

                // 分段切換：技術走勢 / 籌碼動向 / 基本面 / 相關新聞
                Picker("個股分頁", selection: $appState.activeDetailSection) {
                    ForEach(StockDetailSection.allCases) { sec in
                        Text(sec.rawValue).tag(sec)
                    }
                }
                .pickerStyle(.segmented)
                .padding(.horizontal)
                .padding(.vertical, 8)

                // 下方動態內容區
                ScrollView {
                    VStack(spacing: 14) {
                        switch appState.activeDetailSection {
                        case .technical:
                            technicalSection
                        case .chips:
                            chipsSection
                        case .fundamental:
                            fundamentalSection
                        case .news:
                            newsSection
                        }
                    }
                    .padding()
                }
            }
            .navigationTitle("個股詳情")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .navigationBarTrailing) {
                    Button {
                        showSearchSheet = true
                        Task { await vm.search(query: "") }
                    } label: {
                        Label("搜尋", systemImage: "magnifyingglass")
                    }
                }
            }
            .task(id: "\(appState.activeStockId)-\(activeMajorLots)-\(activeMinorLots)") {
                await reload()
            }
            .sheet(isPresented: $showSearchSheet) {
                searchStockSheet
            }
        }
    }

    // MARK: - 固定頂部報價列

    private func fixedQuoteHeader(_ stock: StockSummary) -> some View {
        let col = StockTheme.color(for: stock.change)
        return HStack(alignment: .center) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(stock.name).font(.title3.bold())
                    Text(stock.stockId).font(.subheadline.monospacedDigit()).foregroundColor(.secondary)
                    MarketBadge(market: stock.market)
                }
                Text("\(stock.industry)｜成交量 \(stock.volume) 張")
                    .font(.caption2)
                    .foregroundColor(.secondary)
            }

            Spacer()

            VStack(alignment: .trailing, spacing: 2) {
                Text(String(format: "%.2f", stock.price))
                    .font(.title2.bold().monospacedDigit())
                    .foregroundColor(col)
                Text("\(StockTheme.formatSigned(stock.change)) (\(StockTheme.formatSigned(stock.changePct, suffix: "%")))")
                    .font(.caption.monospacedDigit())
                    .foregroundColor(col)
            }

            Button {
                appState.toggleWatch(stock.stockId)
            } label: {
                Image(systemName: appState.isWatched(stock.stockId) ? "star.fill" : "star")
                    .font(.title3)
                    .foregroundColor(StockTheme.accentGold)
                    .padding(.leading, 8)
            }
        }
        .padding(.horizontal)
        .padding(.vertical, 10)
        .background(StockTheme.cardBackground)
    }

    // MARK: - 1. 技術走勢

    private var technicalSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let aligned = vm.alignedChart {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("日 K 線與均線（MA5 / MA20）")
                            .font(.headline)
                        Spacer()
                        if let d = aligned.latestTradeDate {
                            Text("基準 \(d)").font(.caption2).foregroundColor(.secondary)
                        }
                    }
                    CandlestickChartView(points: aligned.points, keyLevels: aligned.keyLevels)
                }
                .padding()
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))

                if let levels = aligned.keyLevels {
                    HStack(spacing: 10) {
                        keyLevelBox("近 20 日支撐", levels.supportPrice, StockTheme.downGreen)
                        keyLevelBox("樞紐參考價", levels.pivotPrice, .secondary)
                        keyLevelBox("近 20 日壓力", levels.resistancePrice, StockTheme.upRed)
                    }
                }
            }
        }
    }

    private func keyLevelBox(_ title: String, _ price: Double, _ color: Color) -> some View {
        VStack(spacing: 4) {
            Text(title).font(.caption2).foregroundColor(.secondary)
            Text(String(format: "%.2f", price))
                .font(.subheadline.bold().monospacedDigit())
                .foregroundColor(color)
        }
        .frame(maxWidth: .infinity)
        .padding(10)
        .background(StockTheme.cardBackground)
        .clipShape(RoundedRectangle(cornerRadius: 10))
    }

    // MARK: - 2. 籌碼動向（雙軸趨勢圖 + 動態張數門檻 + 15 級距 + 三大法人 + 券商分點）

    private var chipsSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            // 6x6 動態大／小股東張數門檻切換器
            VStack(spacing: 6) {
                HStack(spacing: 4) {
                    Text("大戶>")
                        .font(.caption2.bold())
                        .foregroundColor(.secondary)
                    ForEach(majorThresholds, id: \.self) { lots in
                        Button("\(lots)") {
                            appState.setThreshold(for: appState.activeStockId, majorLots: lots, minorLots: activeMinorLots)
                        }
                        .font(.caption2.bold())
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 5)
                        .background(activeMajorLots == lots ? StockTheme.accentGold : StockTheme.cardBackground)
                        .foregroundColor(activeMajorLots == lots ? .black : .primary)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                    }
                }
                HStack(spacing: 4) {
                    Text("散戶<")
                        .font(.caption2.bold())
                        .foregroundColor(.secondary)
                    ForEach(minorThresholds, id: \.self) { lots in
                        Button("\(lots)") {
                            appState.setThreshold(for: appState.activeStockId, majorLots: activeMajorLots, minorLots: lots)
                        }
                        .font(.caption2.bold())
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 5)
                        .background(activeMinorLots == lots ? Color.cyan : StockTheme.cardBackground)
                        .foregroundColor(activeMinorLots == lots ? .black : .primary)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                    }
                }
            }

            // 雙軸對齊趨勢圖
            if let aligned = vm.alignedChart {
                VStack(alignment: .leading, spacing: 8) {
                    Text("股價 × 集保大戶持股（時間軸對齊）")
                        .font(.headline)
                    DualAxisChipChartView(points: aligned.points, majorThresholdLots: activeMajorLots)
                }
                .padding()
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            }

            // 集保大／小股東摘要與 15 級距分佈
            if let chip = vm.chipDetail, let summary = chip.summary {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text("集保股權分散摘要")
                            .font(.headline)
                        Spacer()
                        Text("週更日 \(summary.dataDate)")
                            .font(.caption2)
                            .foregroundColor(.orange)
                    }

                    HStack(spacing: 10) {
                        chipSummaryBox(
                            title: ">\(summary.majorThresholdLots)張大戶",
                            ratio: summary.majorRatioPct,
                            wow: summary.majorRatioWow,
                            holders: summary.majorHolders
                        )
                        chipSummaryBox(
                            title: "<\(summary.minorThresholdLots)張散戶",
                            ratio: summary.minorRatioPct,
                            wow: summary.minorRatioWow,
                            holders: summary.minorHolders
                        )
                    }

                    Divider()

                    ForEach(chip.levels.reversed().prefix(6)) { lvl in
                        HStack(spacing: 8) {
                            Text(lvl.label)
                                .font(.caption2)
                                .frame(width: 78, alignment: .leading)
                            GeometryReader { g in
                                RoundedRectangle(cornerRadius: 3)
                                    .fill(lvl.isMajor ? StockTheme.accentGold : (lvl.isMinor ? Color.blue.opacity(0.6) : Color.gray.opacity(0.5)))
                                    .frame(width: max(4, g.size.width * min(1.0, lvl.ratioPct / 100.0)))
                            }
                            .frame(height: 10)
                            Text(String(format: "%.1f%%", lvl.ratioPct))
                                .font(.caption2.monospacedDigit())
                                .frame(width: 44, alignment: .trailing)
                        }
                    }
                }
                .padding()
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            }

            // 三大法人與融資融券最新動向
            if let inst = vm.detail?.latestInstitutional {
                VStack(alignment: .leading, spacing: 10) {
                    Text("三大法人買賣超與融資融券（\(inst.tradeDate)）")
                        .font(.headline)
                    LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 3), spacing: 8) {
                        instMini("外資", inst.foreignNet)
                        instMini("投信", inst.trustNet)
                        instMini("自營商", inst.dealerNet)
                        instMini("法人合計", inst.totalInstNet)
                        instMini("融資增減", inst.marginChange)
                        instMini("融券增減", inst.shortChange)
                    }
                }
                .padding()
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            }

            // 券商分點進出前五大排行
            if let detail = vm.detail {
                VStack(alignment: .leading, spacing: 10) {
                    Text("主力券商分點進出排行")
                        .font(.headline)
                    HStack(alignment: .top, spacing: 12) {
                        brokerColumn(title: "買超前五", rows: detail.topBuyBrokers, isBuy: true)
                        brokerColumn(title: "賣超前五", rows: detail.topSellBrokers, isBuy: false)
                    }
                }
                .padding()
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            }
        }
    }

    private func chipSummaryBox(title: String, ratio: Double, wow: Double, holders: Int) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption).foregroundColor(.secondary)
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(String(format: "%.2f%%", ratio))
                    .font(.title3.bold().monospacedDigit())
                Text(StockTheme.formatSigned(wow, suffix: "%"))
                    .font(.caption.bold().monospacedDigit())
                    .foregroundColor(StockTheme.color(for: wow))
            }
            Text("人數 \(holders.formatted()) 人")
                .font(.caption2.monospacedDigit())
                .foregroundColor(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(Color(UIColor.tertiarySystemBackground))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private func instMini(_ title: String, _ value: Int) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption2).foregroundColor(.secondary)
            Text("\(value >= 0 ? "+" : "")\(value)張")
                .font(.caption.bold().monospacedDigit())
                .foregroundColor(StockTheme.color(for: value))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(8)
        .background(Color(UIColor.tertiarySystemBackground))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private func brokerColumn(title: String, rows: [BrokerBranch], isBuy: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption.bold())
                .foregroundColor(isBuy ? StockTheme.upRed : StockTheme.downGreen)
            ForEach(rows) { b in
                HStack {
                    HStack(spacing: 3) {
                        if b.isTracked {
                            Image(systemName: "pin.fill")
                                .font(.system(size: 8))
                                .foregroundColor(StockTheme.accentGold)
                        }
                        Text(b.brokerName)
                            .font(.caption2)
                            .lineLimit(1)
                    }
                    Spacer()
                    Text("\(b.netLots >= 0 ? "+" : "")\(b.netLots)")
                        .font(.caption2.bold().monospacedDigit())
                        .foregroundColor(isBuy ? StockTheme.upRed : StockTheme.downGreen)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - 3. 基本面

    private var fundamentalSection: some View {
        Group {
            if let f = vm.detail?.stock.fundamental {
                VStack(alignment: .leading, spacing: 12) {
                    Text("財報與董監持股（\(f.period)）")
                        .font(.headline)

                    LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 2), spacing: 10) {
                        fundTile("單月營收", String(format: "%.0f 百萬", f.monthlyRevenueMillion), "YoY \(StockTheme.formatSigned(f.revenueYoyPct, decimals: 1, suffix: "%"))")
                        fundTile("EPS / 本益比", String(format: "%.2f 元", f.eps), String(format: "PE %.1f 倍", f.peRatio))
                        fundTile("毛利率", String(format: "%.1f%%", f.grossMarginPct), "獲利能力")
                        fundTile("營益率", String(format: "%.1f%%", f.operatingMarginPct), "本業效率")
                        fundTile("稅後淨利率", String(format: "%.1f%%", f.netMarginPct), "最終獲利")
                        fundTile("ROE / ROA", String(format: "%.1f%%", f.roePct), String(format: "ROA %.1f%%", f.roaPct))
                        fundTile("董監持股比例", String(format: "%.1f%%", f.insiderHoldingPct), "月變動 \(StockTheme.formatSigned(f.insiderChangePct, suffix: "%"))")
                    }
                }
                .padding()
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            } else {
                Text("尚無基本面資料")
                    .foregroundColor(.secondary)
            }
        }
    }

    private func fundTile(_ title: String, _ main: String, _ sub: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption).foregroundColor(.secondary)
            Text(main).font(.headline.monospacedDigit())
            Text(sub).font(.caption2).foregroundColor(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(Color(UIColor.tertiarySystemBackground))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    // MARK: - 4. 相關新聞

    private var newsSection: some View {
        VStack(spacing: 10) {
            ForEach(vm.detail?.news ?? []) { item in
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text(item.source)
                            .font(.caption2.bold())
                            .foregroundColor(StockTheme.accentGold)
                        Spacer()
                        Text(item.sentiment == "bullish" ? "偏多" : (item.sentiment == "bearish" ? "偏空" : "中性"))
                            .font(.caption2.bold())
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(
                                (item.sentiment == "bullish" ? StockTheme.upRed : (item.sentiment == "bearish" ? StockTheme.downGreen : Color.gray)).opacity(0.2)
                            )
                            .clipShape(Capsule())
                    }
                    Text(item.title)
                        .font(.subheadline.bold())
                    Text(item.summary)
                        .font(.caption)
                        .foregroundColor(.secondary)
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(StockTheme.cardBackground)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            }
        }
    }

    // MARK: - 搜尋切換個股 Sheet

    private var searchStockSheet: some View {
        NavigationStack {
            List(vm.searchResults) { s in
                Button {
                    appState.activeStockId = s.stockId
                    showSearchSheet = false
                } label: {
                    HStack {
                        Text(s.name).font(.headline)
                        Text(s.stockId).font(.caption.monospacedDigit()).foregroundColor(.secondary)
                        MarketBadge(market: s.market)
                        Spacer()
                        Text(String(format: "%.2f", s.price))
                            .font(.subheadline.monospacedDigit())
                            .foregroundColor(StockTheme.color(for: s.change))
                    }
                }
                .buttonStyle(.plain)
            }
            .searchable(text: $searchText, prompt: "輸入代號、名稱或產業（如 2330）")
            .onChange(of: searchText) { q in
                Task { await vm.search(query: q) }
            }
            .navigationTitle("切換個股")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("關閉") { showSearchSheet = false }
                }
            }
        }
    }

    private func reload() async {
        let cfg = appState.threshold(for: appState.activeStockId)
        let days = appState.featureFlags.isVIP ? 120 : 60
        await vm.loadStock(
            stockId: appState.activeStockId,
            majorLots: cfg.majorLots,
            minorLots: cfg.minorLots,
            historyDays: days
        )
    }
}
