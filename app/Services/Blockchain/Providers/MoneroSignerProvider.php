<?php

declare(strict_types=1);

namespace App\Services\Blockchain\Providers;

use App\Models\DepositAddress;
use App\Services\Blockchain\Broadcasters\RemoteBlockchainBroadcaster;
use App\Services\Blockchain\Providers\Contracts\BlockchainProvider;
use App\Services\Blockchain\ValueObjects\BlockchainTransaction;
use RuntimeException;

/**
 * Deposit detection for signer-held networks (address group driver `signer`):
 * the signer's wallet watches every derived subaddress, so detection is a
 * wallet-rpc scan, not a public explorer query. No public API can see Monero
 * transfers — the private view key never leaves the signer.
 */
class MoneroSignerProvider implements BlockchainProvider
{
    public function __construct(
        private readonly string $network,
        private readonly RemoteBlockchainBroadcaster $broadcaster,
    ) {}

    public function network(): string
    {
        return $this->network;
    }

    /**
     * @param  array<int, string>  $addresses
     * @return array<int, BlockchainTransaction>
     */
    public function fetchTransactions(array $addresses): array
    {
        if ($addresses === []) {
            return [];
        }

        $wanted = array_fill_keys(array_values($addresses), true);

        $indices = DepositAddress::query()
            ->withoutGlobalScopes()
            ->where('network', $this->network)
            ->whereIn('address', array_values($addresses))
            ->pluck('derivation_index')
            ->map(fn ($index) => (int) $index)
            ->all();

        if ($indices === []) {
            return [];
        }

        $transfers = $this->broadcaster->incomingTransactions($this->network, $indices);

        if ($transfers === null) {
            throw new RuntimeException("Signer incoming scan failed for {$this->network}");
        }

        $transactions = [];

        foreach ($transfers as $transfer) {
            $to = (string) ($transfer['address'] ?? '');

            // Only addresses that were requested — the wallet is shared, so
            // unrelated wallet activity must not become a deposit row.
            if (! isset($wanted[$to])) {
                continue;
            }

            $transactions[] = new BlockchainTransaction(
                network: $this->network,
                txHash: (string) $transfer['tx_hash'],
                toAddress: $to,
                amount: (string) $transfer['amount'],
                confirmations: (int) ($transfer['confirmations'] ?? 0),
            );
        }

        return $transactions;
    }
}
