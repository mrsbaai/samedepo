<?php

use App\Models\BlockchainScanState;
use App\Models\Customer;
use App\Models\Deposit;
use App\Models\DepositAddress;
use App\Models\PlatformSettings;
use App\Models\TreasuryPayout;
use App\Models\TreasurySweep;
use App\Models\TreasuryWallet;
use App\Models\User;
use App\Models\Withdrawal;
use App\Services\Blockchain\AddressGenerator;
use App\Services\Blockchain\Broadcasters\BlockchainBroadcaster;
use App\Services\Blockchain\Broadcasters\RemoteBlockchainBroadcaster;
use App\Services\Blockchain\Broadcasters\ReportsLastError;
use App\Services\Blockchain\Broadcasters\SpeedsUpTransactions;
use App\Services\Blockchain\CustomerAddressProvisioner;
use App\Services\Blockchain\DepositCreditor;
use App\Services\Blockchain\DepositScanner;
use App\Services\Blockchain\NetworkProvisioner;
use App\Services\Blockchain\Providers\MoneroSignerProvider;
use App\Services\Blockchain\StuckTransactionService;
use App\Services\Blockchain\TreasurySweepService;
use App\Services\Blockchain\WithdrawalProcessor;
use App\Services\Blockchain\WithdrawalQuote;
use App\Support\Network;
use Illuminate\Http\Client\Request;
use Illuminate\Support\Facades\Artisan;
use Illuminate\Support\Facades\Http;

const XMR_PRIMARY = '49xUJKk4CfkQ7jKRgm3KaESpTdVmYRRH9HEvnJ1TioRogYDYnFpAoQeVo8FRfpyz5YA6WkHoaVrxAgo2ttsehmNz87nsotz';
const XMR_SUB1 = '89c5jkmHRzq966ndAw2Z66NhB2a1mzw6REe95mFw9uW1J5vTHhUxqaeNT11ic3SYa9GzAcTqUtZNQcJNM7qNVMqtPeR3Hau';

class MoneroTestBroadcaster implements BlockchainBroadcaster, ReportsLastError, SpeedsUpTransactions
{
    public ?string $withdrawalHash = 'xmrtx123';

    public ?string $fee = '0.00003000';

    public ?string $lastError = null;

    public string $treasuryBalance = '1000.00000000';

    public array $speedUpCalls = [];

    public function broadcastSweep(TreasurySweep $sweep): ?string
    {
        return null;
    }

    public function broadcastWithdrawal(Withdrawal $withdrawal): ?string
    {
        return $this->lastError === null ? $this->withdrawalHash : null;
    }

    public function broadcastPayout(TreasuryPayout $payout): ?string
    {
        return null;
    }

    public function broadcastTopUp(string $network, int $sourceIndex, int $destinationIndex, string $amount, string $fee): ?string
    {
        return null;
    }

    public function estimateWithdrawalFee(Withdrawal $withdrawal): ?string
    {
        return $this->fee;
    }

    public function estimateFee(string $network, bool $tokenTransfer = true): ?string
    {
        return $this->fee;
    }

    public function estimateTransferResources(string $network, bool $tokenTransfer, ?string $destination = null, ?int $sourceIndex = null): ?array
    {
        return $this->fee === null ? null : ['fee' => $this->fee, 'energy' => null];
    }

    public function getNativeBalance(string $network, int $index): ?string
    {
        return $this->treasuryBalance;
    }

    public function getTokenBalance(string $network, int $index): ?string
    {
        return null;
    }

    public function getTronResource(int $index): ?array
    {
        return null;
    }

    public function getTransactionReceipt(string $network, string $txHash): ?array
    {
        return ['status' => 'confirmed', 'fee' => '0.00003000', 'confirmations' => 3];
    }

    public function lastError(): ?string
    {
        return $this->lastError;
    }

    public function speedUp(string $network, int $index, string $txHash): ?array
    {
        $this->speedUpCalls[] = compact('network', 'index', 'txHash');

        return null;
    }
}

function xmrOwner(): array
{
    $owner = User::factory()->create(['role' => 'owner']);
    $customer = Customer::factory()->create(['user_id' => $owner->id]);
    PlatformSettings::instance();

    return [$owner, $customer];
}

function xmrScanner(): DepositScanner
{
    return new DepositScanner([
        new MoneroSignerProvider('monero', new RemoteBlockchainBroadcaster('https://signer.test', 'key')),
    ]);
}

// B1 — registry -----------------------------------------------------------------

test('monero is a disabled native direct-settlement network', function () {
    $network = Network::get('monero');

    expect($network['label'])->toBe('Monero')
        ->and($network['symbol'])->toBe('XMR')
        ->and($network['decimals'])->toBe(8)
        ->and($network['family'])->toBe('monero')
        ->and($network['chain'])->toBe('monero')
        ->and($network['kind'])->toBe('native')
        ->and($network['native_key'])->toBe('monero')
        ->and($network['confirmations'])->toBe(3)
        ->and($network['scan_interval'])->toBe(5)
        ->and($network['provider'])->toBe(['driver' => 'monero_signer'])
        ->and($network['fallback_provider'] ?? null)->toBeNull()
        ->and($network['coingecko_id'])->toBe('monero')
        ->and($network['explorer_tx'])->toBe('https://xmrchain.net/tx/{hash}')
        ->and($network['address_group'])->toBe('monero')
        ->and($network['xpub'])->toBeNull()
        ->and($network['slug'])->toBe('monero')
        ->and($network['icon'])->toBe('xmr')
        ->and($network['enabled'])->toBeFalse()
        ->and($network['settings']['withdrawal_min_usd'])->toBe('100.00')
        ->and($network['settings']['sweep_min_usd'])->toBe('0.00')
        ->and(Network::settlesDirectly('monero'))->toBeTrue()
        ->and(Network::settlesDirectly('bitcoin'))->toBeFalse()
        ->and(Network::enabledKeys())->not->toContain('monero')
        ->and(Network::chainLabel('monero'))->toBe('Monero')
        ->and(Network::nativeSymbol('monero'))->toBe('XMR')
        ->and(Network::nativeKey('monero'))->toBe('monero');
});

test('monero valuations use the monero feed', function () {
    expect(Network::coingeckoId('monero'))->toBe('monero')
        ->and(Network::valuationKeys())->toContain('monero');
});

// B2 — signer-derived addresses ---------------------------------------------------

test('address generator derives monero subaddresses through the signer', function () {
    config([
        'blockchain.signer.url' => 'https://signer.test',
        'blockchain.signer.api_key' => 'key',
    ]);

    Http::fake(fn () => Http::response(['data' => ['address' => XMR_SUB1]]));

    expect(app(AddressGenerator::class)->generate('monero', 7))->toBe(XMR_SUB1)
        ->and(app(AddressGenerator::class)->deriveTreasuryAddress('monero', 0))->toBe(XMR_SUB1);

    Http::assertSent(fn (Request $request) => str_ends_with($request->url(), '/derive-address')
        && $request->data()['network'] === 'monero'
        && $request->data()['index'] === 7);
});

test('signer derivation failure throws and provisions no address rows', function () {
    config([
        'blockchain.signer.url' => 'https://signer.test',
        'blockchain.signer.api_key' => 'key',
        'networks.networks.monero.enabled' => true,
    ]);

    Http::fake(fn () => Http::response(['error' => 'unreachable'], 503));

    [, $customer] = xmrOwner();

    expect(fn () => app(CustomerAddressProvisioner::class)->provision($customer))
        ->toThrow(RuntimeException::class);

    expect(DepositAddress::where('network', 'monero')->exists())->toBeFalse();
});

test('network provisioner creates the monero treasury wallet via the signer', function () {
    config([
        'blockchain.signer.url' => 'https://signer.test',
        'blockchain.signer.api_key' => 'key',
        'networks.networks.monero.enabled' => true,
    ]);

    Http::fake(fn () => Http::response(['data' => ['address' => XMR_PRIMARY]]));

    $messages = app(NetworkProvisioner::class)->provision('monero');

    $wallet = TreasuryWallet::where('network', 'monero')->first();
    expect($wallet)->not->toBeNull()
        ->and($wallet->derivation_index)->toBe(0)
        ->and($wallet->address)->toBe(XMR_PRIMARY)
        ->and($messages)->not->toBeEmpty();

    Http::assertSent(fn (Request $request) => $request->data()['index'] === 0);
});

// B3 — detection ------------------------------------------------------------------

/**
 * Fake the signer /incoming endpoint; the transfers list is read per request
 * so a test can change it between scans.
 */
function xmrIncomingFake(array &$transfers): void
{
    Http::fake(function (Request $request) use (&$transfers) {
        return str_ends_with($request->url(), '/incoming')
            ? Http::response(['data' => ['transactions' => $transfers]])
            : Http::response(['data' => ['fee' => '0.00003000']]);
    });
}

test('scan creates a pending deposit and credits it at 3 confirmations with direct settlement', function () {
    config(['networks.networks.monero.enabled' => true]);
    [$owner, $customer] = xmrOwner();
    $address = DepositAddress::factory()->create([
        'customer_id' => $customer->id, 'network' => 'monero',
        'address' => XMR_SUB1, 'derivation_index' => 7,
    ]);
    $wallet = TreasuryWallet::factory()->create(['network' => 'monero', 'available_funds' => 0]);

    $transfers = [
        ['tx_hash' => 'aa'.str_repeat('1', 62), 'address' => XMR_SUB1, 'index' => 7, 'amount' => '0.50000000', 'confirmations' => 1],
    ];
    xmrIncomingFake($transfers);

    xmrScanner()->scan();

    $deposit = Deposit::where('network', 'monero')->first();
    expect($deposit->status)->toBe('pending')
        ->and($deposit->confirmation_count)->toBe(1)
        ->and($deposit->swept_at)->toBeNull();

    app(DepositCreditor::class)->credit();
    expect($deposit->fresh()->status)->toBe('pending');

    $transfers = [
        ['tx_hash' => 'aa'.str_repeat('1', 62), 'address' => XMR_SUB1, 'index' => 7, 'amount' => '0.50000000', 'confirmations' => 3],
    ];

    // The first scan arm's next_scan_at; reset it so the follow-up scan runs.
    BlockchainScanState::where('network', 'monero')->update(['next_scan_at' => null]);
    xmrScanner()->scan();
    app(DepositCreditor::class)->credit();

    $deposit->refresh();
    expect($deposit->status)->toBe('credited')
        ->and($deposit->swept_at)->not->toBeNull()
        // Direct settlement: the treasury holds the gross amount immediately.
        ->and($wallet->fresh()->available_funds)->toBe('0.50000000');

    // No sweep row is ever created for a direct-settlement network.
    (new TreasurySweepService(new MoneroTestBroadcaster))->sweep();
    expect(TreasurySweep::where('network', 'monero')->exists())->toBeFalse();
});

test('a vanished pool transaction is never credited', function () {
    config(['networks.networks.monero.enabled' => true]);
    [$owner, $customer] = xmrOwner();
    DepositAddress::factory()->create([
        'customer_id' => $customer->id, 'network' => 'monero',
        'address' => XMR_SUB1, 'derivation_index' => 7,
    ]);
    TreasuryWallet::factory()->create(['network' => 'monero', 'available_funds' => 0]);

    $transfers = [
        ['tx_hash' => 'bb'.str_repeat('2', 62), 'address' => XMR_SUB1, 'index' => 7, 'amount' => '0.50000000', 'confirmations' => 0],
    ];
    xmrIncomingFake($transfers);
    xmrScanner()->scan();
    expect(Deposit::where('network', 'monero')->first()->status)->toBe('pending');

    // The tx drops out of the pool (double-spend / dropped relay).
    $transfers = [];
    BlockchainScanState::where('network', 'monero')->update(['next_scan_at' => null]);
    xmrScanner()->scan();
    app(DepositCreditor::class)->credit();

    $deposit = Deposit::where('network', 'monero')->first();
    expect($deposit->status)->toBe('pending')
        ->and($deposit->confirmation_count)->toBe(0)
        ->and($deposit->swept_at)->toBeNull()
        ->and(TreasuryWallet::where('network', 'monero')->first()->available_funds)->toBe('0.00000000');
});

test('incoming scan posts derivation indexes and keeps only requested addresses', function () {
    config(['networks.networks.monero.enabled' => true]);
    [, $customer] = xmrOwner();
    DepositAddress::factory()->create([
        'customer_id' => $customer->id, 'network' => 'monero',
        'address' => XMR_SUB1, 'derivation_index' => 7,
    ]);

    // Signer returns a transfer for an address Laravel did not ask about.
    $transfers = [
        ['tx_hash' => 'cc'.str_repeat('3', 62), 'address' => '8other'.str_repeat('x', 89), 'index' => 9, 'amount' => '1.00000000', 'confirmations' => 5],
        ['tx_hash' => 'dd'.str_repeat('4', 62), 'address' => XMR_SUB1, 'index' => 7, 'amount' => '1.00000000', 'confirmations' => 5],
    ];
    xmrIncomingFake($transfers);

    xmrScanner()->scan();

    $deposit = Deposit::where('network', 'monero')->sole();
    expect($deposit->tx_hash)->toBe('dd'.str_repeat('4', 62));

    Http::assertSent(fn (Request $request) => str_ends_with($request->url(), '/incoming')
        && $request->data()['indices'] === [7]);
});

// B4 — forfeit settles directly ---------------------------------------------------

test('an expired short payment forfeits straight into the treasury', function () {
    config(['networks.networks.monero.enabled' => true]);
    [$owner, $customer] = xmrOwner();
    $address = DepositAddress::factory()->create([
        'customer_id' => $customer->id, 'network' => 'monero',
        'address' => XMR_SUB1, 'derivation_index' => 7,
    ]);
    $wallet = TreasuryWallet::factory()->create(['network' => 'monero', 'available_funds' => 0]);

    Deposit::factory()->create([
        'deposit_address_id' => $address->id,
        'customer_id' => $customer->id,
        'user_id' => $owner->id,
        'network' => 'monero',
        'gross_amount' => '0.01000000',
        'status' => 'below_minimum',
        'expires_at' => now()->subMinute(),
    ]);

    app(DepositCreditor::class)->expire();

    $deposit = Deposit::where('network', 'monero')->first();
    expect($deposit->status)->toBe('forfeited')
        ->and($deposit->swept_at)->not->toBeNull()
        ->and($wallet->fresh()->available_funds)->toBe('0.01000000');

    (new TreasurySweepService(new MoneroTestBroadcaster))->sweep();
    expect(TreasurySweep::where('network', 'monero')->exists())->toBeFalse();
});

// B5 — withdrawals ------------------------------------------------------------------

test('monero withdrawal takes the native fee out of the amount', function () {
    $owner = User::factory()->create(['role' => 'owner']);
    TreasuryWallet::factory()->create([
        'network' => 'monero', 'derivation_index' => 0,
        'address' => XMR_PRIMARY, 'available_funds' => '10.00000000',
    ]);

    $withdrawal = Withdrawal::factory()->create([
        'user_id' => $owner->id,
        'network' => 'monero',
        'gross_amount' => '1.00000000',
        'network_fee' => null,
        'amount_sent' => null,
        'mode' => 'instant',
        'status' => 'pending',
    ]);

    (new WithdrawalProcessor(new MoneroTestBroadcaster))->process();

    $withdrawal->refresh();
    expect($withdrawal->status)->toBe('sent')
        ->and($withdrawal->amount_sent)->toBe('0.99996400')
        ->and(TreasuryWallet::where('network', 'monero')->first()->available_funds)->toBe('9.00000000');
});

test('monero withdrawal quote is a miner fee', function () {
    $owner = User::factory()->create(['role' => 'owner']);
    TreasuryWallet::factory()->create([
        'network' => 'monero', 'derivation_index' => 0,
        'address' => XMR_PRIMARY, 'available_funds' => '10.00000000',
    ]);

    $quote = (new WithdrawalQuote(new MoneroTestBroadcaster))
        ->quote($owner->id, 'monero', '1.00000000', destination: XMR_SUB1);

    expect($quote['network_fee']['method'])->toBe('miner');
});

test('funds_locked and wallet_syncing block without failing and then succeed', function (string $error) {
    $owner = User::factory()->create(['role' => 'owner']);
    TreasuryWallet::factory()->create([
        'network' => 'monero', 'derivation_index' => 0,
        'address' => XMR_PRIMARY, 'available_funds' => '10.00000000',
    ]);
    $withdrawal = Withdrawal::factory()->create([
        'user_id' => $owner->id,
        'network' => 'monero',
        'gross_amount' => '1.00000000',
        'mode' => 'instant',
        'status' => 'pending',
        'attempts' => 0,
    ]);

    $broadcaster = new MoneroTestBroadcaster;
    $broadcaster->lastError = $error;

    $processor = new WithdrawalProcessor($broadcaster);
    $processor->process();

    $withdrawal->refresh();
    expect($withdrawal->status)->toBe('pending')  // not failed, not exhausted
        ->and($withdrawal->last_error)->toStartWith(explode(':', $error)[0]);

    // Next tick: the block cleared, the withdrawal sends.
    $broadcaster->lastError = null;
    $processor->process();

    $withdrawal->refresh();
    expect($withdrawal->status)->toBe('sent')
        ->and($withdrawal->last_error)->toBeNull();
})->with([
    ['funds_locked: unlocked 0.50000000 required 1.00000000'],
    ['wallet_syncing: wallet still syncing'],
]);

test('funds_locked has friendly owner-facing copy', function () {
    $withdrawal = Withdrawal::factory()->create([
        'user_id' => User::factory()->create(['role' => 'owner'])->id,
        'network' => 'monero',
        'last_error' => 'funds_locked: unlocked 0.50000000 required 1.00000000',
    ]);

    expect($withdrawal->lastErrorLabel())->toBe('Waiting for recent XMR deposits to unlock');
});

test('stuck-transaction speed-up skips monero', function () {
    $owner = User::factory()->create(['role' => 'owner']);
    Withdrawal::factory()->create([
        'user_id' => $owner->id,
        'network' => 'monero',
        'status' => 'sent',
        'tx_hash' => 'ee'.str_repeat('5', 62),
        'sent_at' => now()->subHour(),
        'last_broadcast_at' => now()->subHour(),
    ]);
    TreasuryWallet::factory()->create(['network' => 'monero', 'derivation_index' => 0]);

    $broadcaster = new MoneroTestBroadcaster;
    (new StuckTransactionService($broadcaster))->run();

    expect($broadcaster->speedUpCalls)->toBeEmpty();
});

test('settlement dry run includes monero', function () {
    config([
        'blockchain.signer.url' => 'https://signer.test',
        'blockchain.signer.api_key' => 'key',
        'networks.networks.monero.enabled' => true,
    ]);
    TreasuryWallet::factory()->create([
        'network' => 'monero', 'derivation_index' => 0,
        'address' => XMR_PRIMARY, 'available_funds' => '1.00000000',
    ]);

    Http::fake(fn (Request $request) => match (true) {
        str_ends_with($request->url(), '/balance') => Http::response(['data' => ['balance' => '10.00000000']]),
        str_ends_with($request->url(), '/fee') => Http::response(['data' => ['fee' => '0.00003000']]),
        default => Http::response(['data' => ['ok' => true, 'tx_hash' => 'dryhash', 'checks' => [['name' => 'c', 'ok' => true]]]]),
    });

    Artisan::call('app:settlement-dry-run', ['--network' => ['monero']]);

    $output = Artisan::output();
    expect($output)->toContain('monero')
        ->and($output)->toContain('WITHDRAWAL');
});

// B2 — address validation ------------------------------------------------------------

test('monero address regex accepts standard subaddress and integrated addresses', function () {
    $regex = config('networks.address_groups.monero.address_regex');

    expect(preg_match($regex, '4'.str_repeat('a', 94)))->toBe(1)   // standard
        ->and(preg_match($regex, '8'.str_repeat('a', 94)))->toBe(1)   // subaddress
        ->and(preg_match($regex, '4'.str_repeat('a', 105)))->toBe(1)  // integrated
        ->and(preg_match($regex, '0'.str_repeat('a', 94)))->toBe(0)
        ->and(preg_match($regex, 'bc1q'.str_repeat('a', 38)))->toBe(0)
        ->and(preg_match($regex, '4'.str_repeat('a', 93)))->toBe(0)
        ->and(preg_match($regex, '4'.str_repeat('0', 94)))->toBe(0); // '0' excluded from base58
});

// B6 — surfaces -----------------------------------------------------------------------

test('enabled monero appears on public surfaces', function () {
    config(['networks.networks.monero.enabled' => true]);
    Network::flush();

    $this->get('/')->assertOk()->assertSee('Monero');
    $this->get('/api-docs')->assertOk()->assertSee('XMR');
});
